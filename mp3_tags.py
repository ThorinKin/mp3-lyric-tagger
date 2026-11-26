# -*- coding: utf-8 -*-
# 读取 MP3 标签与 LRC，将指定信息写入经回读校验的 MP3 副本。
from dataclasses import dataclass
from hashlib import file_digest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import re
import shutil

from mutagen.id3 import ID3, ID3NoHeaderError, TALB, TIT2, TPE1, TXXX
from mutagen.mp3 import MP3

TEXT_FIELDS = {"TIT2": "歌名", "TPE1": "歌手", "TALB": "专辑"}
TEXT_FRAMES = {"TIT2": TIT2, "TPE1": TPE1, "TALB": TALB}
LYRICS_KEY = "TXXX:LYRICS"
TIMESTAMP = re.compile(r"\[\d+:\d{2}(?:[.:]\d+)?\]")


@dataclass(frozen=True)
class TrackTags:
    fields: dict[str, str]
    has_lyrics: bool


def load_tags(path: Path, *, load_v1: bool) -> ID3:
    try:
        return ID3(path, translate=False, load_v1=load_v1)
    except ID3NoHeaderError:
        with path.open("rb") as source:
            if source.read(3) == b"ID3":
                raise
        return ID3()


def read_track(path: Path) -> TrackTags:
    tags = load_tags(path, load_v1=True)
    fields = {key: " / ".join(tags[key].text) if key in tags else "" for key in TEXT_FIELDS}
    return TrackTags(fields, LYRICS_KEY in tags)


def read_lyrics(path: Path) -> str:
    try:
        lyrics = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError(f"{path.name} 不是 UTF-8 编码的 LRC") from error
    if "\0" in lyrics or not TIMESTAMP.search(lyrics):
        raise ValueError(f"{path.name} 需要包含有效的逐行歌词时间戳")
    return lyrics


def save_copy(
    source: Path,
    output_dir: Path,
    fields: dict[str, str],
    lyrics_path: Path | None = None,
    *,
    replace_lyrics: bool = False,
) -> Path:
    lyrics = read_lyrics(lyrics_path) if lyrics_path is not None else None
    if not fields and lyrics is None:
        raise ValueError("没有需要写入的内容")

    original = load_tags(source, load_v1=False)
    if original.size and original.version[1] not in (3, 4):
        raise ValueError(f"暂无法安全改写 ID3v{original.version[0]}.{original.version[1]}")
    with source.open("rb") as audio:
        header = audio.read(10)
    if original.size and (original.size > source.stat().st_size or header[5] & 0x10):
        raise ValueError("暂无法安全改写此 MP3 的 ID3 标签结构")
    if LYRICS_KEY in original and lyrics is not None and not replace_lyrics:
        raise ValueError("MP3 已有 LYRICS，请先确认是否替换")
    MP3(source)

    version = original.version[1] if original.size else 3
    updated = load_tags(source, load_v1=False)
    expected = {key: [value] for key, value in fields.items()}
    for key, value in fields.items():
        updated.add(TEXT_FRAMES[key](encoding=1, text=[value]))
    if lyrics is not None:
        updated.add(TXXX(encoding=1, desc="LYRICS", text=[lyrics]))
        expected[LYRICS_KEY] = [lyrics]

    # Write the ID3v2 tag separately so the original audio and trailing ID3v1 stay byte-identical.
    tag_bytes = BytesIO()
    updated.save(tag_bytes, v1=0, v2_version=version, padding=lambda _info: 0)
    with TemporaryDirectory(prefix=".addlrc-", dir=output_dir) as temp_dir:
        staged = Path(temp_dir) / "output.mp3"
        with source.open("rb") as audio, staged.open("wb") as destination:
            destination.write(tag_bytes.getvalue())
            audio.seek(original.size)
            shutil.copyfileobj(audio, destination)

        saved = load_tags(staged, load_v1=False)
        if saved.version[1] != version:
            raise ValueError("回读发现 ID3 版本不一致")
        if any(key not in saved or list(saved[key].text) != value for key, value in expected.items()):
            raise ValueError("回读发现新标签内容不一致")
        before = {key: repr(frame) for key, frame in original.items() if key not in expected}
        after = {key: repr(frame) for key, frame in saved.items() if key not in expected}
        if before != after or sorted(original.unknown_frames) != sorted(saved.unknown_frames):
            raise ValueError("回读发现其他 ID3 标签发生变化")
        with source.open("rb") as audio, staged.open("rb") as destination:
            audio.seek(original.size)
            destination.seek(saved.size)
            if file_digest(audio, "sha256").digest() != file_digest(destination, "sha256").digest():
                raise ValueError("回读发现音频或文件尾部标签发生变化")

        # On Windows rename fails if the destination exists, including a concurrent output.
        index = 0
        while True:
            suffix = f" ({index})" if index else ""
            output = output_dir / f"{source.stem}{suffix}.mp3"
            try:
                staged.rename(output)
                return output
            except FileExistsError:
                index += 1
