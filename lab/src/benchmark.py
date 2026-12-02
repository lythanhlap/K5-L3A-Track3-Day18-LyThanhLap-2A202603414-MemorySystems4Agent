from __future__ import annotations

import json
import tempfile
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import estimate_tokens

COLUMNS = (
    "Agent",
    "Agent tokens only",
    "Prompt tokens processed",
    "Cross-session recall",
    "Response quality",
    "Memory growth (bytes)",
    "Compactions",
)
UNKNOWN_MARKERS = ("chưa có thông tin", "không biết", "không nhớ")


@dataclass
class BenchmarkRow:
    agent_name: str
    agent_tokens_only: int
    prompt_tokens_processed: int
    recall_score: float
    response_quality: float
    memory_growth_bytes: int
    compactions: int


def load_conversations(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, list):
        raise ValueError(f"{path} phải chứa một danh sách conversation")
    return data


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


def _hit_ratio(answer: str, expected: list[str]) -> float:
    if not expected:
        return 0.0
    normalized = _norm(answer)
    return sum(_norm(item) in normalized for item in expected) / len(expected)


def recall_points(answer: str, expected: list[str]) -> float:
    """Cho 1 điểm nếu khớp đủ, 0.5 nếu khớp một phần, còn lại 0."""
    ratio = _hit_ratio(answer, expected)
    if ratio == 1:
        return 1.0
    return 0.5 if ratio > 0 else 0.0


def heuristic_quality(answer: str, expected: list[str]) -> float:
    """Chấm theo từ khóa (4 điểm), độ ngắn (0.5) và cách diễn đạt (0.5)."""
    if not (answer or "").strip():
        return 0.0
    score = 4 * _hit_ratio(answer, expected)
    if estimate_tokens(answer) <= 80:
        score += 0.5
    normalized = _norm(answer)
    if not any(marker in normalized for marker in UNKNOWN_MARKERS):
        score += 0.5
    return round(score, 2)


def run_agent_benchmark(agent_name: str, agent, conversations: list[dict[str, Any]], config) -> BenchmarkRow:
    users = sorted({str(conv["user_id"]) for conv in conversations})
    size_before = sum(agent.memory_file_size(user) for user in users)
    threads = []
    recall_scores = []
    quality_scores = []

    for index, conv in enumerate(conversations):
        user_id = str(conv["user_id"])
        prefix = f"{agent_name}:{user_id}:{index:02d}-{conv.get('id', index)}"
        train_thread = f"{prefix}:train"
        threads.append(train_thread)
        for turn in conv.get("turns", []):
            agent.reply(user_id, train_thread, turn)

        for q_index, item in enumerate(conv.get("recall_questions", [])):
            recall_thread = f"{prefix}:recall-{q_index}"
            threads.append(recall_thread)
            result = agent.reply(user_id, recall_thread, item["question"])
            answer = str(result.get("response", ""))
            expected = item.get("expected_contains", [])
            recall_scores.append(recall_points(answer, expected))
            quality_scores.append(heuristic_quality(answer, expected))

    return BenchmarkRow(
        agent_name=agent_name,
        agent_tokens_only=sum(agent.token_usage(t) for t in threads),
        prompt_tokens_processed=sum(agent.prompt_token_usage(t) for t in threads),
        recall_score=round(sum(recall_scores) / len(recall_scores), 3) if recall_scores else 0.0,
        response_quality=round(sum(quality_scores) / len(quality_scores), 2) if quality_scores else 0.0,
        memory_growth_bytes=sum(agent.memory_file_size(user) for user in users) - size_before,
        compactions=sum(agent.compaction_count(t) for t in threads),
    )


def format_rows(rows: list[BenchmarkRow]) -> str:
    lines = ["| " + " | ".join(COLUMNS) + " |", "|" + "---|" * len(COLUMNS)]
    for row in rows:
        lines.append(
            f"| {row.agent_name} | {row.agent_tokens_only} | {row.prompt_tokens_processed} "
            f"| {row.recall_score:.3f} | {row.response_quality:.2f} "
            f"| {row.memory_growth_bytes} | {row.compactions} |"
        )
    return "\n".join(lines)


def run_suite(title: str, conversations: list[dict[str, Any]], base_config) -> str:
    rows = []
    with tempfile.TemporaryDirectory(prefix="day18-bench-") as tmp:
        for name, agent_cls in (("Baseline", BaselineAgent), ("Advanced", AdvancedAgent)):
            state_dir = Path(tmp) / name.lower()
            state_dir.mkdir()
            config = replace(base_config, state_dir=state_dir)
            agent = agent_cls(config, force_offline=True)
            rows.append(run_agent_benchmark(name, agent, conversations, config))
    turns = sum(len(conv.get("turns", [])) for conv in conversations)
    questions = sum(len(conv.get("recall_questions", [])) for conv in conversations)
    header = f"## {title} — {len(conversations)} conversation, {turns} lượt, {questions} câu recall"
    return header + "\n\n" + format_rows(rows)


def main() -> None:
    config = load_config(Path(__file__).resolve().parents[2])
    standard = load_conversations(config.data_dir / "conversations.json")
    stress = load_conversations(config.data_dir / "advanced_long_context.json")
    print(f"Compact threshold = {config.compact_threshold_tokens} tokens, keep = {config.compact_keep_messages} messages\n")
    print(run_suite("Standard benchmark", standard, config))
    print()
    print(run_suite("Long-Context Stress benchmark", stress, config))


if __name__ == "__main__":
    main()
