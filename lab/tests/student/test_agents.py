from __future__ import annotations

import unicodedata
from dataclasses import replace
from pathlib import Path

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import CompactMemoryManager, UserProfileStore


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def make_config(tmp_path: Path):
    config = load_config(tmp_path)
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return replace(config, state_dir=state_dir, compact_threshold_tokens=80, compact_keep_messages=2)


def test_user_markdown_read_write_edit(tmp_path: Path) -> None:
    root = tmp_path / "profiles"
    store = UserProfileStore(root)
    assert store.read_text("khoa") == ""
    assert store.file_size("khoa") == 0

    original = "- location: Cần Thơ\n- birthplace: Cần Thơ\n- pet: mèo Mun\n"
    path = store.write_text("khoa", original)
    assert path.is_file() and path.name == "User.md"
    assert store.read_text("khoa") == original

    updated = "- location: Vũng Tàu\n- birthplace: Cần Thơ\n- pet: mèo Mun\n"
    assert store.edit_text("khoa", "Cần Thơ", "Vũng Tàu") is True
    assert store.read_text("khoa") == updated
    assert store.edit_text("khoa", "Hải Phòng", "x") is False
    assert store.file_size("khoa") == len(updated.encode("utf-8"))
    assert UserProfileStore(root).read_text("khoa") == updated
    assert store.read_text("other") == ""
    assert store.path_for("../../hack").resolve().is_relative_to(root.resolve())


def test_compact_trigger(tmp_path: Path) -> None:
    manager = CompactMemoryManager(threshold_tokens=60, keep_messages=2)
    manager.append("t", "user", "Mình tên là Bảo Châu.")
    messages = [f"Đoạn kể chuyện dài số {index}. " * 8 for index in range(8)]
    for text in messages:
        manager.append("t", "user", text)

    ctx = manager.context("t")
    assert ctx["compactions"] == manager.compaction_count("t")
    assert ctx["compactions"] >= 2
    assert ctx["messages"] == [{"role": "user", "content": text} for text in messages[-2:]]
    assert "bảo châu" in _norm(ctx["summary"])
    assert manager.compaction_count("other") == 0
    assert manager.context("other")["messages"] == []


def test_cross_session_recall(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    baseline = BaselineAgent(config, force_offline=True)
    advanced = AdvancedAgent(config, force_offline=True)
    teach = "Mình tên là Bảo Châu. Mình đang sống ở Cần Thơ và làm data engineer."
    baseline.reply("chau", "teach", teach)
    advanced.reply("chau", "teach", teach)
    advanced.reply("chau", "teach", "Mình không còn ở Cần Thơ nữa, giờ mình chuyển sang sống ở Vũng Tàu.")
    advanced.reply("chau", "teach", "Tuần sau mình đi công tác ở Hà Nội.")
    advanced.reply("chau", "teach", "Mình có còn ở Cần Thơ không?")

    restarted = AdvancedAgent(config, force_offline=True)
    answer = _norm(restarted.reply("chau", "fresh", "Mình tên gì, đang ở đâu và làm nghề gì?")["response"])
    assert "bảo châu" in answer
    assert "vũng tàu" in answer
    assert "data engineer" in answer
    assert "cần thơ" not in answer
    assert "hà nội" not in answer

    question = "Mình tên gì?"
    assert "bảo châu" not in _norm(baseline.reply("chau", "fresh", question)["response"])
    assert "bảo châu" in _norm(baseline.reply("chau", "teach", question)["response"])
    assert "bảo châu" not in _norm(restarted.reply("someone", "fresh2", question)["response"])


def test_compact_reduces_prompt_load_on_long_thread(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    baseline = BaselineAgent(config, force_offline=True)
    advanced = AdvancedAgent(config, force_offline=True)
    for index in range(30):
        text = ("Một đoạn nhật ký kỹ thuật khá dài về pipeline dữ liệu. " * 6) + str(index)
        baseline.reply("reader", "long", text)
        advanced.reply("reader", "long", text)

    assert advanced.compaction_count("long") > 0
    assert baseline.compaction_count("long") == 0
    assert 0 < advanced.prompt_token_usage("long") < baseline.prompt_token_usage("long") / 2
