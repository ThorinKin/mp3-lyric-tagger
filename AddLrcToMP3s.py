# -*- coding: utf-8 -*-
# 提供 Windows 拖拽工作区，编辑单首 MP3 标签或批量将同名 LRC 写入副本。
from dataclasses import dataclass
from pathlib import Path
import sys

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPushButton,
    QSplitter, QVBoxLayout, QWidget,
)

from mp3_tags import TEXT_FIELDS, TrackTags, read_track, save_copy

FILE_ROLE = Qt.ItemDataRole.UserRole


def local_paths(event) -> list[Path]:
    return [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]


class FileList(QListWidget):
    files_dropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        if local_paths(event):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if local_paths(event):
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = local_paths(event)
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()


class LyricsBox(QGroupBox):
    file_dropped = Signal(object)

    def __init__(self):
        super().__init__("歌词")
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        paths = local_paths(event)
        if len(paths) == 1 and paths[0].suffix.lower() == ".lrc":
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = local_paths(event)
        if len(paths) == 1 and paths[0].suffix.lower() == ".lrc":
            self.file_dropped.emit(paths[0])
            event.acceptProposedAction()


@dataclass(frozen=True)
class WriteJob:
    source: Path
    fields: dict[str, str]
    lyrics: Path | None
    replace_lyrics: bool = False


class WriteWorker(QThread):
    progress = Signal(str)
    completed = Signal(list, list, list)

    def __init__(self, jobs: list[WriteJob], output_dir: Path, *, batch: bool, parent):
        super().__init__(parent)
        self.jobs = jobs
        self.output_dir = output_dir
        self.batch = batch

    def run(self):
        outputs, skipped, errors = [], [], []
        # Probe the directory once; save_copy also handles errors occurring during a write.
        try:
            from tempfile import TemporaryFile
            with TemporaryFile(dir=self.output_dir):
                pass
        except OSError as error:
            self.completed.emit([], [], [f"无法写入输出目录 {self.output_dir}\n{error}"])
            return

        for index, job in enumerate(self.jobs, 1):
            self.progress.emit(f"正在处理 {index}/{len(self.jobs)}  {job.source.name}")
            try:
                if self.batch and read_track(job.source).has_lyrics:
                    skipped.append(f"{job.source.name}：已有 LYRICS")
                    continue
                output = save_copy(
                    job.source, self.output_dir, job.fields, job.lyrics,
                    replace_lyrics=job.replace_lyrics,
                )
                outputs.append(output)
            except Exception as error:
                errors.append(f"{job.source.name}：{error}")
        self.completed.emit(outputs, skipped, errors)


class MainWindow(QMainWindow):
    def __init__(self, output_dir: Path):
        super().__init__()
        self.output_dir = output_dir
        self.files: dict[str, Path] = {}
        self.track: TrackTags | None = None
        self.source: Path | None = None
        self.manual_lyrics: Path | None = None
        self.worker: WriteWorker | None = None
        self.unpaired: list[str] = []
        self.setWindowTitle("MP3 歌词与标签")
        self.resize(890, 510)

        self.file_list = FileList()
        self.file_list.files_dropped.connect(self.add_files)
        self.file_list.currentItemChanged.connect(self.select_file)
        add = QPushButton("添加文件…")
        add.clicked.connect(self.choose_files)
        remove = QPushButton("移除所选")
        remove.clicked.connect(self.remove_file)

        left = QGroupBox("工作区")
        left_layout = QVBoxLayout(left)
        left_layout.addWidget(QLabel("将 MP3 和 LRC 拖到列表中"))
        left_layout.addWidget(self.file_list)
        list_actions = QHBoxLayout()
        list_actions.addWidget(add)
        list_actions.addWidget(remove)
        left_layout.addLayout(list_actions)

        self.fields = {key: QLineEdit() for key in TEXT_FIELDS}
        form = QFormLayout()
        for key, field in self.fields.items():
            form.addRow(TEXT_FIELDS[key], field)
            field.textChanged.connect(self.refresh)

        self.lyrics_box = LyricsBox()
        lyrics_layout = QVBoxLayout(self.lyrics_box)
        self.lyrics_state = QLabel()
        self.lyrics_state.setWordWrap(True)
        self.lyrics_choice = QLabel()
        self.lyrics_choice.setWordWrap(True)
        self.lyrics_choice.setTextFormat(Qt.TextFormat.PlainText)
        self.include_lyrics = QCheckBox("写入本次选择的 LRC")
        self.include_lyrics.setChecked(True)
        self.include_lyrics.toggled.connect(self.refresh)
        lyrics_layout.addWidget(self.lyrics_state)
        lyrics_layout.addWidget(self.lyrics_choice)
        lyrics_layout.addWidget(self.include_lyrics)
        lyrics_actions = QHBoxLayout()
        choose_lyrics = QPushButton("选取 LRC…")
        choose_lyrics.clicked.connect(self.choose_lyrics)
        reset_lyrics = QPushButton("清除手动选择")
        reset_lyrics.clicked.connect(self.reset_lyrics)
        lyrics_actions.addWidget(choose_lyrics)
        lyrics_actions.addWidget(reset_lyrics)
        lyrics_layout.addLayout(lyrics_actions)
        self.lyrics_box.file_dropped.connect(self.set_lyrics)

        self.editor = QGroupBox("当前 MP3")
        editor_layout = QVBoxLayout(self.editor)
        self.selection_label = QLabel()
        self.selection_label.setWordWrap(True)
        self.selection_label.setTextFormat(Qt.TextFormat.PlainText)
        self.draft_label = QLabel()
        editor_layout.addWidget(self.selection_label)
        editor_layout.addLayout(form)
        editor_layout.addWidget(self.lyrics_box)
        editor_layout.addWidget(self.draft_label)
        editor_layout.addStretch()

        self.single_button = QPushButton("写入单首 MP3")
        self.single_button.clicked.connect(self.write_single)
        self.batch_button = QPushButton("批量写入歌词")
        self.batch_button.clicked.connect(self.write_batch)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(self.single_button)
        actions.addWidget(self.batch_button)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(self.editor)
        split.setSizes([370, 460])
        self.workspace = QWidget()
        layout = QVBoxLayout(self.workspace)
        layout.addWidget(split, 1)
        directory_label = QLabel(f"输出目录：{output_dir}")
        directory_label.setTextFormat(Qt.TextFormat.PlainText)
        directory_label.setWordWrap(True)
        layout.addWidget(directory_label)
        layout.addLayout(actions)
        self.setCentralWidget(self.workspace)
        self.statusBar().showMessage("请选择 MP3 或将文件拖入工作区")
        self.refresh()

    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "添加文件", "", "音频与歌词 (*.mp3 *.lrc)")
        self.add_files([Path(path) for path in paths])

    def add_files(self, paths: list[Path]):
        rejected = []
        first_mp3 = None
        for path in paths:
            key = path.name.casefold()
            if path.suffix.lower() not in {".mp3", ".lrc"} or not path.is_file():
                rejected.append(f"{path.name}：仅接收 MP3 和 LRC 文件")
                continue
            if key in self.files:
                rejected.append(f"{path.name}：工作区已存在同名文件")
                continue
            self.files[key] = path
            item = QListWidgetItem(path.name)
            item.setData(FILE_ROLE, path)
            self.file_list.addItem(item)
            if first_mp3 is None and path.suffix.lower() == ".mp3":
                first_mp3 = item
        if self.file_list.currentItem() is None and first_mp3 is not None:
            self.file_list.setCurrentItem(first_mp3)
        self.refresh_list()
        if rejected:
            self.show_message("部分文件未加入", f"未加入 {len(rejected)} 个文件。", rejected)

    def remove_file(self):
        item = self.file_list.currentItem()
        if item is not None:
            path = item.data(FILE_ROLE)
            self.files.pop(path.name.casefold())
            self.file_list.takeItem(self.file_list.row(item))
            self.refresh_list()

    def match_lyrics(self, source: Path) -> Path | None:
        return self.files.get(source.with_suffix(".lrc").name.casefold())

    def refresh_list(self):
        for index in range(self.file_list.count()):
            item = self.file_list.item(index)
            path = item.data(FILE_ROLE)
            if path.suffix.lower() == ".mp3":
                state = "已配对" if self.match_lyrics(path) else "未配对"
            else:
                state = "LRC"
            item.setText(f"{path.name}  |  {state}")
            item.setToolTip(str(path))
        self.refresh()

    def select_file(self, current, _previous=None):
        self.source = None
        self.track = None
        self.manual_lyrics = None
        self.include_lyrics.setChecked(True)
        for field in self.fields.values():
            field.clear()
        if current is not None:
            path = current.data(FILE_ROLE)
            if path.suffix.lower() == ".mp3":
                self.source = path
                try:
                    self.track = read_track(path)
                    for key, value in self.track.fields.items():
                        self.fields[key].setText(value)
                except Exception as error:
                    self.show_message("标签读取失败", path.name, [str(error)], warning=True)
        self.refresh()

    def choose_lyrics(self):
        path, _ = QFileDialog.getOpenFileName(self, "选取歌词", "", "歌词 (*.lrc)")
        if path:
            self.set_lyrics(Path(path))

    def set_lyrics(self, path: Path):
        if self.track is None:
            return
        if not path.is_file() or path.suffix.lower() != ".lrc":
            self.show_message("歌词文件无效", "请选择 LRC 文件。", warning=True)
            return
        self.manual_lyrics = path
        self.include_lyrics.setChecked(True)
        self.refresh()

    def reset_lyrics(self):
        self.manual_lyrics = None
        self.refresh()

    def changed_fields(self) -> dict[str, str]:
        if self.track is None:
            return {}
        values = {key: field.text().strip() for key, field in self.fields.items()}
        return {key: value for key, value in values.items() if value and value != self.track.fields[key]}

    def refresh(self):
        self.editor.setEnabled(self.track is not None)
        self.selection_label.setText(self.source.name if self.source else "请选择一首 MP3")
        existing = "有" if self.track and self.track.has_lyrics else "无"
        self.lyrics_state.setText(f"原文件内嵌歌词：{existing}")
        matched = self.match_lyrics(self.source) if self.source else None
        if self.manual_lyrics:
            choice = f"本次写入（手动）：{self.manual_lyrics.name}"
        elif matched:
            choice = f"本次写入（同名配对）：{matched.name}"
        else:
            choice = "拖入 LRC，或将同名 LRC 加入工作区"
        self.lyrics_choice.setText(choice)
        self.include_lyrics.setEnabled(bool(self.manual_lyrics or matched))
        lyrics_selected = bool(self.include_lyrics.isChecked() and (self.manual_lyrics or matched))
        self.draft_label.setText("当前有未写入的编辑" if self.changed_fields() or self.manual_lyrics else "")
        self.single_button.setEnabled(bool(self.track and (self.changed_fields() or lyrics_selected)))
        self.batch_button.setEnabled(any(path.suffix.lower() == ".mp3" for path in self.files.values()))

    def confirm_write(self, fields: dict[str, str], replace_lyrics: bool) -> bool:
        changes = [
            f"{TEXT_FIELDS[key]}：{self.track.fields[key]} → {value}"
            for key, value in fields.items() if self.track.fields[key]
        ]
        if replace_lyrics:
            changes.append("替换当前 MP3 已有的 LYRICS")
        if not changes:
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("确认写入副本")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText("\n".join(changes))
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def write_single(self):
        if self.source is None or self.track is None:
            return
        fields = self.changed_fields()
        lyrics = None
        if self.include_lyrics.isChecked():
            lyrics = self.manual_lyrics or self.match_lyrics(self.source)
        replace_lyrics = self.track.has_lyrics and lyrics is not None
        if self.confirm_write(fields, replace_lyrics):
            self.start_work([WriteJob(self.source, fields, lyrics, replace_lyrics)], batch=False)

    def write_batch(self):
        jobs, unpaired = [], []
        for path in self.files.values():
            if path.suffix.lower() != ".mp3":
                continue
            lyrics = self.match_lyrics(path)
            if lyrics is None:
                unpaired.append(f"{path.name}：没有同名 LRC")
            else:
                jobs.append(WriteJob(path, {}, lyrics))
        if not jobs:
            self.show_message("没有可处理的配对", "请在工作区添加同名的 MP3 和 LRC。", unpaired)
            return
        self.start_work(jobs, batch=True, unpaired=unpaired)

    def start_work(self, jobs: list[WriteJob], *, batch: bool, unpaired: list[str] | None = None):
        self.unpaired = unpaired or []
        self.workspace.setEnabled(False)
        self.worker = WriteWorker(jobs, self.output_dir, batch=batch, parent=self)
        self.worker.progress.connect(self.statusBar().showMessage)
        self.worker.completed.connect(self.finish_work)
        self.worker.finished.connect(self.worker.deleteLater)
        self.worker.start()

    def finish_work(self, outputs: list[Path], skipped: list[str], errors: list[str]):
        self.worker = None
        self.workspace.setEnabled(True)
        skipped = self.unpaired + skipped
        summary = f"生成 {len(outputs)} 个副本，跳过 {len(skipped)} 个，失败 {len(errors)} 个。"
        self.statusBar().showMessage(str(outputs[0]) if len(outputs) == 1 else summary)
        details = [f"已生成：{path}" for path in outputs]
        details += [f"跳过：{reason}" for reason in skipped]
        details += [f"失败：{reason}" for reason in errors]
        self.show_message("处理完成" if not errors else "输出失败", summary, details, warning=bool(errors))
        if len(outputs) == 1 and not skipped and not errors:
            self.draft_label.setText(f"已生成副本：{outputs[0].name}")

    def show_message(self, title: str, message: str, details=(), *, warning=False):
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning if warning else QMessageBox.Icon.Information)
        box.setWindowTitle(title)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(message)
        if details:
            box.setInformativeText(details[0] if len(details) == 1 else "展开可查看文件明细。")
            box.setDetailedText("\n".join(details))
        box.exec()

    def closeEvent(self, event):
        if self.worker is not None:
            event.ignore()
        else:
            super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    location = sys.executable if getattr(sys, "frozen", False) else __file__
    window = MainWindow(Path(location).resolve().parent)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
