from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from vi_text import find_known_locations, normalize_text, split_sentences

# Schema gợi ý (CHO SẴN): các field mà câu hỏi recall trong `lab/raw-data/` cần tới.
# Không bắt buộc lưu đúng dạng key-value này (lưu câu khẳng định nguyên văn rồi truy xuất
# theo từ khoá cũng được); tách fact thành field có cấu trúc là hướng bonus "Entity extraction".
PROFILE_FIELDS = {
    "name": "Tên",
    "location": "Nơi ở hiện tại",
    "profession": "Nghề nghiệp hiện tại",
    "response_style": "Style trả lời mong muốn",
    "interests": "Mối quan tâm kỹ thuật",
    "favorite_drink": "Đồ uống yêu thích",
    "favorite_food": "Món ăn yêu thích",
    "pet": "Thú cưng",
}

# Style trả lời được tách thành nhiều "khía cạnh" để câu nói sau chỉ ghi đè đúng khía cạnh
# mà nó nhắc tới (ví dụ "hãy giữ câu trả lời gọn" không xoá mất "3 bullet" đã nói trước đó).
STYLE_KEYS = ("style_length", "style_format", "style_examples", "style_tradeoff", "style_structure")
# Field dạng danh sách: giá trị mới được gộp thêm vào thay vì ghi đè.
LIST_FIELDS = {"interests"}
MAX_LIST_ITEMS = 6


# ---------------------------------------------------------------------------
# Estimator dùng chung cho mọi agent
# ---------------------------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """Ước lượng token ≈ số ký tự / 4 (làm tròn lên). Chuỗi rỗng/khoảng trắng → 0."""

    stripped = (text or "").strip()
    if not stripped:
        return 0
    return max(1, (len(stripped) + 3) // 4)


# ---------------------------------------------------------------------------
# Lớp 2: hồ sơ bền vững User.md
# ---------------------------------------------------------------------------

_SAFE_USER_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_FACT_LINE = re.compile(r"^- ([a-z_]+): (.*)$", re.MULTILINE)
PROFILE_HEADER = "# User Profile\n\n"


@dataclass
class UserProfileStore:
    """Persistent storage for `User.md` — mỗi user một file `<root>/<user>/User.md`."""

    root_dir: Path

    def path_for(self, user_id: str) -> Path:
        user_id = str(user_id)
        if _SAFE_USER_ID.fullmatch(user_id):
            folder = user_id
        else:
            # ID có ký tự lạ (../, \, :, dấu tiếng Việt...) → slug + hash để
            # (1) không thoát khỏi root, (2) hai ID khác nhau không trùng thư mục.
            slug = re.sub(r"[^A-Za-z0-9_-]+", "_", user_id).strip("_")[:40] or "user"
            digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:12]
            folder = f"{slug}-{digest}"
        root = Path(self.root_dir).resolve()
        path = (root / folder / "User.md").resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"Unsafe user id: {user_id!r}")
        return path

    def read_text(self, user_id: str) -> str:
        path = self.path_for(user_id)
        if not path.exists():
            return ""
        with open(path, "r", encoding="utf-8", newline="") as handle:
            return handle.read()

    def write_text(self, user_id: str, content: str) -> Path:
        path = self.path_for(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        # newline="" để Windows không đổi \n thành \r\n → kích thước file ổn định giữa các OS.
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        return path

    def edit_text(self, user_id: str, search_text: str, replacement: str) -> bool:
        content = self.read_text(user_id)
        if not search_text or search_text not in content:
            return False
        self.write_text(user_id, content.replace(search_text, replacement, 1))
        return True

    def file_size(self, user_id: str) -> int:
        path = self.path_for(user_id)
        return path.stat().st_size if path.exists() else 0

    # ----- helper đọc/ghi fact dạng "- key: value" -----

    def facts(self, user_id: str) -> dict[str, str]:
        """Đọc các dòng `- key: value` trong User.md thành dict (dòng sau thắng dòng trước)."""

        return {key: value.strip() for key, value in _FACT_LINE.findall(self.read_text(user_id))}

    def upsert_facts(self, user_id: str, updates: dict[str, str]) -> bool:
        """Ghi/cập nhật fact. Fact đã có thì `edit_text` đúng dòng đó (correction thay fact cũ)."""

        changed = False
        for key, value in updates.items():
            value = normalize_text(value)
            if not value:
                continue
            current = self.facts(user_id)
            if key in LIST_FIELDS and key in current:
                value = merge_list_values(current[key], value)
            if current.get(key) == value:
                continue
            new_line = f"- {key}: {value}"
            if key in current:
                self.edit_text(user_id, f"- {key}: {current[key]}", new_line)
            else:
                content = self.read_text(user_id) or PROFILE_HEADER
                if not content.endswith("\n"):
                    content += "\n"
                self.write_text(user_id, content + new_line + "\n")
            changed = True
        return changed


def merge_list_values(old: str, new: str) -> str:
    """Gộp hai danh sách "a, b" + "b, c" → "a, b, c" (không trùng, giữ tối đa MAX_LIST_ITEMS)."""

    items: list[str] = []
    for item in [*old.split(","), *new.split(",")]:
        item = item.strip()
        if item and item.casefold() not in {x.casefold() for x in items}:
            items.append(item)
    return ", ".join(items[-MAX_LIST_ITEMS:])


# ---------------------------------------------------------------------------
# Trích fact từ câu của người dùng
# ---------------------------------------------------------------------------


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


_QUESTION_HINT = re.compile(r"\b(?:gì|ở đâu|bao nhiêu|như thế nào|thế nào|phải không)\b")
_HYPOTHETICAL_START = ("nếu ", "giả sử ", "ví dụ như ")
_CLAUSE_SPLIT = re.compile(r"[,;:]|\s+nhưng\s+|\s+song\s+")
_STOP_WORDS = (" và ", " như ", " nhưng ", " mỗi ", " vào ", " để ", " vì ", " khi ", " rồi ", " hơn ")

_NAME_PATTERNS = (
    re.compile(r"(?:mình|tôi|em|tớ)\s+tên\s+là\s+([^,.;!?]+)", re.IGNORECASE),
    re.compile(r"tên\s+(?:của\s+)?(?:mình|tôi|em|tớ)\s+là\s+([^,.;!?]+)", re.IGNORECASE),
)
_DRINK_PATTERNS = (
    re.compile(r"(?:đồ|thức)\s+uống\s+(?:yêu thích|ưa thích|ruột)(?:\s+của\s+(?:mình|tôi|em|tớ))?\s+(?:vẫn\s+)?là\s+([^,.;!?]+)", re.IGNORECASE),
    re.compile(r"(?:thích|hay|thường|vẫn)\s+uống\s+([^,.;!?]+)", re.IGNORECASE),
)
_FOOD_PATTERNS = (
    re.compile(r"món(?:\s+ăn)?\s+(?:yêu thích|ưa thích|ruột)(?:\s+của\s+(?:mình|tôi|em|tớ))?\s+(?:vẫn\s+)?là\s+([^,.;!?]+)", re.IGNORECASE),
)
_PET_PATTERN = re.compile(r"nuôi\s+(?:một\s+|1\s+)?(?:bé\s+|con\s+|chú\s+|em\s+)?([^,.;!?]+)", re.IGNORECASE)
_INTEREST_CUE = re.compile(r"(?:thích|quan tâm(?:\s+nhiều)?\s+(?:đến|tới)|đam mê)\s+(.+)", re.IGNORECASE)
# Từ kỹ thuật viết bằng chữ Latin không dấu, bắt đầu bằng chữ hoa: Python, AI, MLOps, RAG...
_TECH_WORD = re.compile(r"(?<!\w)[A-Z][A-Za-z0-9+#-]*(?!\w)")

_ROLE_EN = re.compile(
    # Tối đa 2 từ bổ nghĩa đứng trước (backend, MLOps, data...), bỏ các từ Việt không dấu như "sang", "cho".
    r"\b((?:(?!(?:sang|cho|la|lam|va|nghe)\b)[A-Za-z][A-Za-z0-9+#.-]*\s+){0,2}"
    r"(?:engineer|developer|manager|scientist|designer|analyst|researcher|architect|consultant|tester|intern))\b",
    re.IGNORECASE,
)
_ROLE_VI = re.compile(r"(lập trình viên|kỹ sư|giáo viên|giảng viên|bác sĩ|y tá|sinh viên|kế toán|luật sư|nhà nghiên cứu|nhà thiết kế)")

_LOCATION_CUES = (" ở ", "sống", "chuyển", "dọn")
_LOCATION_NEG_BEFORE = ("không", "lúc đầu", "trước đó", "trước đây", "từng", "nhắc", "đi họp", "công tác", "du lịch", "đừng")
_LOCATION_NOISE_AFTER = ("chỉ là", "đi họp", "bay ra họp", "công tác", "du lịch")
_ROLE_CUES = ("làm", "nghề", " là ", "chuyển sang", "công việc")
# Nghề phải đứng NGAY sau một trong các từ này ("làm backend engineer", "vẫn là MLOps engineer").
_ROLE_RIGHT_BEFORE = ("làm", "là", "nghề", "sang")
_ROLE_NEG_BEFORE = ("không còn", "không phải", "không làm", "đừng", "trước đây", "từng", "chứ không")


def is_question(sentence: str) -> bool:
    text = _fold(sentence).strip()
    return text.endswith("?") or bool(_QUESTION_HINT.search(text))


def _cut(value: str) -> str:
    """Cắt giá trị tại từ nối đầu tiên ("và", "như", "nhưng"...) rồi bỏ dấu câu thừa."""

    value = f" {normalize_text(value)} "
    lowered = value.casefold()
    end = len(value)
    for stop in _STOP_WORDS:
        index = lowered.find(stop)
        if index != -1:
            end = min(end, index)
    return value[:end].strip(" .,;:!?\"'")


def _valid(value: str, max_words: int = 6) -> bool:
    return bool(value) and "gì" not in _fold(value) and len(value.split()) <= max_words


def _locations_in_clause(clause: str) -> list[tuple[str, bool]]:
    """Trả về [(địa danh, có_phải_nơi_ở_hiện_tại)] theo thứ tự xuất hiện trong mệnh đề."""

    folded = f" {_fold(clause)} "
    if not any(cue in folded for cue in _LOCATION_CUES):
        return []
    found = find_known_locations(clause)
    text = normalize_text(clause)
    result = []
    for index, (name, start) in enumerate(found):
        prev_end = found[index - 1][1] + len(found[index - 1][0]) if index else 0
        next_start = found[index + 1][1] if index + 1 < len(found) else len(text)
        before = _fold(text[prev_end:start])
        after = _fold(text[start + len(name):next_start])
        negative = (
            any(marker in before for marker in _LOCATION_NEG_BEFORE)
            or before.rstrip().endswith("từ")  # "từ Huế sang Đà Nẵng" → Huế là nơi cũ
            or any(marker in after for marker in _LOCATION_NOISE_AFTER)
        )
        result.append((name, not negative))
    return result


def _roles_in_clause(clause: str) -> list[tuple[str, bool]]:
    folded = f" {_fold(clause)} "
    if "đùa" in folded or not any(cue in folded for cue in _ROLE_CUES):
        return []
    matches = [(m.group(1), m.start(1)) for m in _ROLE_EN.finditer(clause)]
    matches += [(m.group(1), m.start(1)) for m in _ROLE_VI.finditer(clause)]
    matches.sort(key=lambda item: item[1])
    result = []
    for index, (role, start) in enumerate(matches):
        prev_end = matches[index - 1][1] + len(matches[index - 1][0]) if index else 0
        before = _fold(clause[prev_end:start])
        if not before.rstrip().endswith(_ROLE_RIGHT_BEFORE):
            continue  # "phần sinh viên học được..." không phải câu nói về nghề
        negative = any(marker in before for marker in _ROLE_NEG_BEFORE)
        result.append((normalize_text(role), not negative))
    return result


def _style_facets(sentence: str) -> dict[str, str]:
    text = _fold(sentence)
    if not any(word in text for word in ("trả lời", "giải thích", "style")):
        return {}
    if not any(word in text for word in ("muốn", "thích", "hãy", "ưu tiên", "giữ", "style")):
        return {}
    facets: dict[str, str] = {}
    if "ngắn" in text or "gọn" in text or "lan man" in text:
        facets["style_length"] = "ngắn gọn"
    count = re.search(r"(\d+)\s*bullet", text)
    if count:
        facets["style_format"] = f"{count.group(1)} bullet"
    elif "bullet" in text:
        facets["style_format"] = "bullet"
    if "thực chiến" in text:
        facets["style_examples"] = "có ví dụ thực chiến"
    elif "ví dụ" in text:
        facets["style_examples"] = "có ví dụ thực tế"
    if "trade-off" in text:
        facets["style_tradeoff"] = "nhấn trade-off"
    if "cấu trúc" in text:
        facets["style_structure"] = "có cấu trúc"
    return facets


def _interests(sentence: str) -> list[str]:
    match = _INTEREST_CUE.search(sentence)
    if not match:
        return []
    items = []
    for raw in re.split(r",|\s+và\s+", match.group(1)):
        item = _cut(raw)
        if item.casefold().startswith("và "):
            item = item[3:]
        if item and len(item.split()) <= 4 and _TECH_WORD.search(item):
            items.append(item)
    return items


def extract_profile_updates(message: str) -> dict[str, str]:
    """Biến câu người dùng thành fact ổn định (dict str → str).

    1. Tách câu; bỏ câu hỏi và câu giả định ("Nếu...").
    2. Mỗi field có rule riêng; địa danh/nghề được xét theo từng mệnh đề để phân biệt
       nơi ở thật với "không còn ở", "chỉ là nơi đi họp", "câu đùa"...
    3. Câu sau trong cùng message thắng câu trước (correction).
    """

    updates: dict[str, str] = {}
    for sentence in split_sentences(message):
        folded = _fold(sentence)
        if is_question(sentence) or folded.startswith(_HYPOTHETICAL_START):
            continue

        for pattern in _NAME_PATTERNS:
            match = pattern.search(sentence)
            if match:
                value = _cut(match.group(1))
                if _valid(value, max_words=4):
                    updates["name"] = value

        for clause in _CLAUSE_SPLIT.split(sentence):
            for location, current in _locations_in_clause(clause):
                if current:
                    updates["location"] = location
            for role, current in _roles_in_clause(clause):
                if current:
                    updates["profession"] = role

        for pattern in _DRINK_PATTERNS:
            match = pattern.search(sentence)
            if match and _valid(_cut(match.group(1))):
                updates["favorite_drink"] = _cut(match.group(1))
                break
        for pattern in _FOOD_PATTERNS:
            match = pattern.search(sentence)
            if match and _valid(_cut(match.group(1))):
                updates["favorite_food"] = _cut(match.group(1))
        match = _PET_PATTERN.search(sentence)
        if match and _valid(_cut(match.group(1))):
            updates["pet"] = _cut(match.group(1))

        interests = _interests(sentence)
        if interests:
            updates["interests"] = merge_list_values(updates.get("interests", ""), ", ".join(interests))
        updates.update(_style_facets(sentence))
    return updates


def facts_from_messages(messages: list[dict[str, str]]) -> dict[str, str]:
    """Gom fact từ các message user theo thứ tự thời gian (dùng cho Baseline và summary)."""

    facts: dict[str, str] = {}
    for message in messages:
        if message.get("role") != "user":
            continue
        for key, value in extract_profile_updates(message.get("content", "")).items():
            if key in LIST_FIELDS and key in facts:
                value = merge_list_values(facts[key], value)
            facts[key] = value
    return facts


# ---------------------------------------------------------------------------
# Trả lời câu hỏi recall từ một dict fact (dùng chung cho cả hai agent)
# ---------------------------------------------------------------------------

_ASK_FIELD = {
    "name": re.compile(r"\btên\b|là ai"),
    "location": re.compile(r"ở đâu|nơi ở|sống|(?:còn|đang|vẫn|hiện) ở"),
    "profession": re.compile(r"nghề|làm gì|công việc"),
    "response_style": re.compile(r"style|kiểu trả lời|cách trả lời"),
    "interests": re.compile(r"quan tâm|sở thích"),
    "favorite_drink": re.compile(r"đồ uống|thức uống|uống gì"),
    "favorite_food": re.compile(r"món ăn|ăn gì|món"),
    "pet": re.compile(r"nuôi|thú cưng"),
}
_RECALL_REQUEST = re.compile(r"nhắc lại|tóm tắt|cho (?:mình|tôi) biết|kể lại|bạn (?:có )?biết")


def is_recall_request(message: str) -> bool:
    return any(is_question(s) for s in split_sentences(message)) or bool(_RECALL_REQUEST.search(_fold(message)))


def requested_fields(message: str) -> list[str]:
    text = _fold(message)
    fields = [key for key, pattern in _ASK_FIELD.items() if pattern.search(text)]
    if "là ai" in text or "tóm tắt" in text:  # câu hỏi tổng hợp về bản thân
        for key in ("name", "profession", "interests"):
            if key not in fields:
                fields.append(key)
    return [key for key in PROFILE_FIELDS if key in fields]


def style_text(facts: dict[str, str]) -> str:
    parts = [facts[key] for key in STYLE_KEYS if facts.get(key)]
    return ", ".join(parts) or facts.get("response_style", "")


def answer_from_facts(message: str, facts: dict[str, str]) -> str | None:
    """Trả lời câu hỏi recall từ facts; None nếu message không phải câu hỏi recall."""

    if not is_recall_request(message):
        return None
    fields = requested_fields(message)
    if not fields:
        return None
    parts = []
    for key in fields:
        value = style_text(facts) if key == "response_style" else facts.get(key, "")
        label = PROFILE_FIELDS[key]
        parts.append(f"{label}: {value}" if value else f"{label}: mình chưa có thông tin")
    return "; ".join(parts) + "."


# ---------------------------------------------------------------------------
# Lớp 3: compact memory
# ---------------------------------------------------------------------------

_SUMMARY_FACTS = "Facts:"
_SUMMARY_NOTES = "Notes:"
_NOTE_WORDS = 12


def _parse_summary(summary: str) -> tuple[dict[str, str], list[str]]:
    facts: dict[str, str] = {}
    notes: list[str] = []
    for line in (summary or "").splitlines():
        if line.startswith(_SUMMARY_FACTS):
            for pair in line[len(_SUMMARY_FACTS):].split(" | "):
                if "=" in pair:
                    key, value = pair.split("=", 1)
                    facts[key.strip()] = value.strip()
        elif line.startswith(_SUMMARY_NOTES):
            notes = [n.strip() for n in line[len(_SUMMARY_NOTES):].split(" | ") if n.strip()]
    return facts, notes


def summarize_messages(messages: list[dict[str, str]], max_items: int = 6, previous_summary: str = "") -> str:
    """Tóm tắt heuristic: giữ FACT (kế thừa summary cũ, fact mới thắng) + vài ghi chú ngắn.

    Kết quả có dạng:
        Facts: name=Ngọc An | location=Huế
        Notes: user: 12 từ đầu của message... | assistant: ...
    """

    facts, notes = _parse_summary(previous_summary)
    for key, value in facts_from_messages(messages).items():
        if key in LIST_FIELDS and key in facts:
            value = merge_list_values(facts[key], value)
        facts[key] = value
    for message in messages:
        words = normalize_text(message.get("content", "")).split()
        if words:
            gist = " ".join(words[:_NOTE_WORDS]) + ("..." if len(words) > _NOTE_WORDS else "")
            notes.append(f"{message.get('role', 'user')}: {gist}".replace("|", "/"))
    lines = []
    if facts:
        lines.append(_SUMMARY_FACTS + " " + " | ".join(f"{k}={v}" for k, v in facts.items()))
    if notes:
        lines.append(_SUMMARY_NOTES + " " + " | ".join(notes[-max_items:]))
    return "\n".join(lines)


@dataclass
class CompactMemoryManager:
    """Giữ nguyên `keep_messages` message gần nhất; phần cũ hơn được nén vào summary."""

    threshold_tokens: int
    keep_messages: int
    state: dict[str, dict[str, object]] = field(default_factory=dict)

    def _thread(self, thread_id: str) -> dict[str, object]:
        if thread_id not in self.state:
            self.state[thread_id] = {"messages": [], "summary": "", "compactions": 0}
        return self.state[thread_id]

    def context_tokens(self, thread_id: str) -> int:
        ctx = self.context(thread_id)
        return estimate_tokens(ctx["summary"]) + sum(estimate_tokens(m["content"]) for m in ctx["messages"])

    def append(self, thread_id: str, role: str, content: str) -> None:
        thread = self._thread(thread_id)
        thread["messages"].append({"role": role, "content": content})
        keep = max(0, int(self.keep_messages))
        if self.context_tokens(thread_id) > self.threshold_tokens and len(thread["messages"]) > keep:
            cut = len(thread["messages"]) - keep
            old, thread["messages"] = thread["messages"][:cut], thread["messages"][cut:]
            thread["summary"] = summarize_messages(old, previous_summary=str(thread["summary"]))
            thread["compactions"] = int(thread["compactions"]) + 1

    def context(self, thread_id: str) -> dict[str, object]:
        thread = self.state.get(thread_id) or {"messages": [], "summary": "", "compactions": 0}
        return {
            "messages": [dict(m) for m in thread["messages"]],
            "summary": str(thread["summary"]),
            "compactions": int(thread["compactions"]),
        }

    def compaction_count(self, thread_id: str) -> int:
        return int(self.context(thread_id)["compactions"])