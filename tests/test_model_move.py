"""单个模型换位置：只搬自己的文件、可取消、拔了盘不偷偷重下。"""

from __future__ import annotations

import threading

import pytest

from lcsay import model_cleanup, model_move, ocr_models, speaker_models


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path / "data"))
    folder = speaker_models.speaker_dir()
    (folder / "campplus.onnx").write_bytes(b"a" * 5000)
    (folder / "segmentation.onnx.part").write_bytes(b"b" * 100)
    return tmp_path


def test_move_takes_only_model_files_and_can_go_back(home):
    old = speaker_models.speaker_dir()
    (old / "keep.txt").write_text("mine")
    result = model_move.move("speaker", home / "盘")
    assert result.folder == home / "盘" / "speaker" == speaker_models.speaker_dir()
    assert (result.moved, result.leftover) == (2, [])
    assert sorted(p.name for p in result.folder.iterdir()) == ["campplus.onnx",
                                                               "segmentation.onnx.part"]
    assert [p.name for p in old.iterdir()] == ["keep.txt"]
    model_move.move("speaker", None)
    assert speaker_models.speaker_dir() == old and (old / "campplus.onnx").is_file()


def test_delete_leaves_other_files_in_the_chosen_folder(home):
    model_move.move("speaker", home / "disk")
    there = speaker_models.speaker_dir()
    (there / "photo.jpg").write_bytes(b"x")
    model_cleanup.delete_speaker()
    assert [p.name for p in there.iterdir()] == ["photo.jpg"]
    assert not model_cleanup.speaker_deletable()


def test_cancel_changes_nothing(home):
    cancel = threading.Event()
    cancel.set()
    old = speaker_models.speaker_dir()
    with pytest.raises(model_move.MoveCanceled):
        model_move.move("speaker", home / "disk", cancel=cancel)
    assert speaker_models.speaker_dir() == old and len(model_move.files("speaker")) == 2
    assert not list((home / "disk").rglob("*.*"))


def test_missing_folder_is_not_recreated_or_redownloaded(home):
    model_move.move("ocr", home / "usb")
    ocr_models.ocr_dir().rmdir()
    assert not ocr_models.ocr_dir().exists() and not ocr_models.status()["installed"]
    with pytest.raises(OSError):
        ocr_models.download()
    assert not (home / "usb" / "ocr").exists()


def test_model_found_elsewhere_is_copied_and_kept(home, monkeypatch):
    """模型在 HuggingFace 缓存里：复制到选的位置，原件不动。"""
    from lcsay import models

    cache = home / "nohome" / ".cache" / "huggingface" / "hub"
    there = cache / "models--handy-computer--Qwen3-ASR-0.6B-gguf" / "snapshots" / "abc"
    there.mkdir(parents=True)
    (there / models.QWEN3_FILE).write_bytes(b"a" * 100)
    monkeypatch.setattr(models, "QWEN3_MIN_VALID", 10)
    monkeypatch.setattr("pathlib.Path.home", lambda: home / "nohome")
    monkeypatch.chdir(home)
    monkeypatch.setattr(models, "__file__", str(home / "a" / "b" / "models.py"))

    assert model_move.outside("asr") == there / models.QWEN3_FILE
    result = model_move.move("asr", home / "盘")
    assert result.copied and result.moved == 1
    assert (there / models.QWEN3_FILE).is_file()
    assert models.qwen3_path() == home / "盘" / "qwen3-asr" / models.QWEN3_FILE
    assert model_move.outside("asr") is None


def test_both_sizes_move_together_and_are_deleted_one_by_one(home, monkeypatch):
    from lcsay import model_cleanup, models

    monkeypatch.setattr("pathlib.Path.home", lambda: home / "nohome")
    monkeypatch.chdir(home)
    monkeypatch.setattr(models, "__file__", str(home / "a" / "b" / "models.py"))
    small, large = models.qwen3_target(), models.qwen3_target("1.7b")
    small.parent.mkdir(parents=True, exist_ok=True)
    small.write_bytes(b"s" * 10)
    large.write_bytes(b"l" * 20)
    result = model_move.move("asr", home / "盘", model="1.7b")
    assert result.moved == 2 and not result.copied
    assert not small.exists() and not large.exists()
    small, large = models.qwen3_target(), models.qwen3_target("1.7b")
    assert small.read_bytes() == b"s" * 10 and large.read_bytes() == b"l" * 20
    model_cleanup.delete_asr("vulkan", "1.7b")
    assert small.exists() and not large.exists()
    assert model_cleanup.asr_deletable("vulkan") and not model_cleanup.asr_deletable(
        "vulkan", "1.7b")


def test_the_size_in_use_is_copied_and_the_other_one_moves_along(home, monkeypatch):
    """在用的那个在 HuggingFace 缓存里、另一个是自己下的：一个复制，一个搬走。"""
    from dataclasses import replace

    from lcsay import models

    monkeypatch.setattr(models, "QWEN3_LARGE", replace(models.QWEN3_LARGE, min_valid=10))
    there = (home / "nohome" / ".cache" / "huggingface" / "hub"
             / "models--handy-computer--Qwen3-ASR-1.7B-gguf" / "snapshots" / "abc")
    there.mkdir(parents=True)
    cached = there / models.QWEN3_LARGE.file
    cached.write_bytes(b"l" * 100)
    monkeypatch.setattr("pathlib.Path.home", lambda: home / "nohome")
    monkeypatch.chdir(home)
    monkeypatch.setattr(models, "__file__", str(home / "a" / "b" / "models.py"))
    mine = models.qwen3_target()
    mine.parent.mkdir(parents=True, exist_ok=True)
    mine.write_bytes(b"s" * 10)
    assert model_move.outside("asr") is None and model_move.outside("asr", "1.7b") == cached
    result = model_move.move("asr", home / "盘", model="1.7b")
    assert result.copied and result.moved == 2
    assert cached.exists() and not mine.exists()
    assert models.qwen3_target().exists() and models.qwen3_target("1.7b").exists()
