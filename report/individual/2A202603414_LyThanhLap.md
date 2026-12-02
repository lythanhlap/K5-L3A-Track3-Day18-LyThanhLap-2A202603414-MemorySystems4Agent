# Báo cáo cá nhân — Day18 Track3: Memory Systems for AI Agent

## Thông tin và cách tái hiện

- Họ và tên: Lý Thành Lập
- MSSV: 2A202603414
- Link repo và commit code đã chạy: https://github.com/lythanhlap/K5-L3A-Track3-Day18-LyThanhLap-2A202603414-MemorySystems4Agent.git (commit `c22c63f`)
- Môi trường: Python 3.13.5 trên Windows 11 25H2 64-bit (build 26200).
- Lệnh cài đặt và chạy trong PowerShell từ thư mục gốc của repo:

  ```powershell
  python -m venv .venv
  .\.venv\Scripts\Activate.ps1
  python -m pip install -r lab/config/requirements.txt
  python lab/tools/check_frozen.py
  python lab/tools/test_lab.py --smoke -q
  python lab/tools/test_lab.py lab/tests/autograder -q
  python lab/tools/test_lab.py lab/tests/student -q
  python lab/src/benchmark.py
  ```

## Thiết kế CP1–CP3

**Ba lớp nhớ.**

- _Short-term_: lịch sử từng thread (`SessionState` ở Baseline, `CompactMemoryManager.state[thread_id]` ở Advanced).
- _Persistent_: `UserProfileStore` lưu `state/profiles/<user>/User.md`, mỗi user một file.
- _Compact_: `CompactMemoryManager.append()` vượt `threshold_tokens` thì giữ `keep_messages` message cuối, phần cũ đưa vào `summarize_messages()`.

**Estimator** (`estimate_tokens`): `ceil(len(text.strip()) / 4)`, chuỗi rỗng → 0. Hai agent và benchmark dùng chung một hàm nên số liệu so sánh được với nhau.

**Định dạng hồ sơ.** Markdown, mỗi fact một dòng `- key: value` (name, location, profession, interests, favorite*drink, favorite_food, pet, style*\*). Style trả lời được tách thành nhiều khía cạnh (`style_length`, `style_format`, `style_examples`...). Nhờ vậy câu "giữ câu trả lời gọn" không xóa mất "3 bullet" đã nói trước đó. `interests` là danh sách, mỗi lần chỉ gộp thêm (tối đa 6 mục).

**Correction và nhiễu** (`extract_profile_updates`):

- Bỏ câu hỏi (kết thúc bằng `?` hoặc có "gì / ở đâu / thế nào") và câu giả định bắt đầu bằng "Nếu".
- Địa danh xét theo từng mệnh đề. Nếu đứng sau "không / lúc đầu / trước đó / nhắc / đi họp / công tác", ngay sau "từ" (mẫu "từ Huế sang Đà Nẵng"), hoặc đi trước "chỉ là / đi họp" thì không phải nơi ở.
- Nghề phải đứng ngay sau "làm / là / nghề / sang". Nếu đứng sau "không còn / chứ không / đừng" thì là nghề cũ. Mệnh đề có "đùa" bị bỏ qua.
- Khi có correction, `upsert_facts()` gọi `edit_text()` để thay đúng dòng cũ, nên trong hồ sơ chỉ còn giá trị mới.

**Tách user/thread và an toàn đường dẫn.** Mỗi user một file. Profile chỉ được đọc theo `user_id`. Benchmark đặt tên thread `agent:user:conversation:train/recall-i`. `path_for()` chỉ giữ nguyên ID dạng `[A-Za-z0-9_-]`. ID khác (`../../x`, `C:/x`) đổi thành slug + 12 ký tự SHA-256, sau đó kiểm tra `is_relative_to(root)`, sai thì báo `ValueError`.

## Hai bảng benchmark CP4

Nguồn: `lab/results/benchmark.txt` (offline, threshold 600 token, keep 4 message).

**Standard — 10 conversation, 101 lượt, 14 câu recall**

| Agent    | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
| -------- | ----------------- | ----------------------- | -------------------- | ---------------- | --------------------- | ----------- |
| Baseline | 2770              | 11728                   | 0.000                | 0.50             | 0                     | 0           |
| Advanced | 2811              | 20869                   | 1.000                | 5.00             | 383                   | 0           |

**Long-Context Stress — 1 conversation, 16 lượt, 3 câu recall**

| Agent    | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
| -------- | ----------------- | ----------------------- | -------------------- | ---------------- | --------------------- | ----------- |
| Baseline | 2666              | 21977                   | 0.000                | 0.50             | 0                     | 0           |
| Advanced | 2701              | 8607                    | 1.000                | 5.00             | 306                   | 10          |

- **Recall**: chuẩn hóa NFC + `casefold()` cả câu trả lời lẫn chuỗi kỳ vọng. Đủ hết → 1, một phần → 0.5, không có hoặc expected rỗng → 0. Lấy trung bình trên mọi câu recall.
- **Quality (0–5)** = `4 × (số chuỗi kỳ vọng có mặt / tổng)` + `0.5 nếu ≤ 80 token` + `0.5 nếu không trả lời "chưa có thông tin"`. Đây là heuristic offline, **không phải** đánh giá ngữ nghĩa của LLM thật.
- **Agent tokens only**: tổng `estimate(user) + estimate(assistant)` của mọi lượt, gồm cả lượt recall.
- **Prompt tokens processed**: Baseline cộng toàn bộ lịch sử thread ở mỗi lượt. Advanced cộng `User.md + summary + recent` ở mỗi lượt. Message hiện tại chỉ được tính một lần.
- **Memory growth**: tổng kích thước `User.md` của mọi user trong suite, sau trừ trước. Baseline luôn = 0.
- **Compactions**: tổng trên mọi thread training và recall.
- **State sạch**: mỗi suite tạo `tempfile.TemporaryDirectory()`, mỗi agent một thư mục con, tạo agent mới với `force_offline=True`. Chạy benchmark 2 lần ra kết quả giống hệt nhau.

## Phân tích và test CP5

- **Recall qua instance mới**: Advanced đọc lại `User.md` từ đĩa ở mỗi lượt nên dù tạo instance mới hay thread mới vẫn trả lời được (recall 1.000). Baseline chỉ có lịch sử của thread hiện tại, nên ở thread recall mới recall = 0.
- **Advanced tốn hơn ở hội thoại ngắn**: ở bộ Standard, mỗi conversation chỉ khoảng 10 lượt, chưa lần nào vượt ngưỡng 600 token nên compaction = 0. Advanced vẫn phải xử lý cùng lịch sử như Baseline, cộng thêm `User.md` ở mọi lượt, nên prompt cao hơn (20869 so với 11728). Đây là chi phí phải trả để đổi lấy recall chéo phiên.
- **Thread dài**: ở bộ Stress, prompt của Baseline tăng theo cấp số cộng vì mỗi lượt đọc lại toàn bộ đoạn văn dài. Advanced compact 10 lần, chỉ mang theo summary (Facts + Notes ngắn) cùng 4 message gần nhất, nên prompt giảm từ 21977 xuống 8607.
- **Memory growth**: `User.md` tăng 383 byte (Standard) và 306 byte (Stress). Hồ sơ chỉ giữ fact và correction ghi đè dòng cũ, nên file không phình theo số lượt. Tuy vậy `interests` vẫn tăng dần, nên mình đặt giới hạn 6 mục.
- **Rủi ro**: rule heuristic có thể ghi sai fact khi gặp cách nói lạ (ví dụ địa danh không có trong `KNOWN_LOCATIONS`, nghề không có từ khóa "engineer/developer..."). Summary chỉ giữ 12 từ đầu của mỗi message nên mất chi tiết tin tức. Chấm recall bằng so khớp chuỗi không phát hiện được câu văn lủng củng. Test correction vì vậy còn kiểm tra cả việc giá trị cũ **không** xuất hiện trong câu trả lời.

Bốn test trong `lab/tests/student/test_agents.py` (log: `lab/results/pytest-student.txt`, core: `lab/results/pytest-core.txt`):

1. `test_user_markdown_read_write_edit`: CRUD, `edit_text` trả về False khi không tìm thấy chuỗi, đọc lại bằng instance mới, ID `../../hack` không thoát khỏi root.
2. `test_compact_trigger`: compact ≥ 2 lần, 2 message recent giữ nguyên, tên "Bảo Châu" vẫn nằm trong summary sau nhiều lần nén, thread khác có 0 compaction.
3. `test_cross_session_recall`: ca ngoài dataset (Cần Thơ → Vũng Tàu, đi công tác Hà Nội, câu hỏi chứa địa danh cũ). Advanced restart vẫn trả lời "Vũng Tàu" và "data engineer", không nhắc "Cần Thơ" hay "Hà Nội". Baseline quên ở thread mới. User khác không đọc được hồ sơ.
4. `test_compact_reduces_prompt_load_on_long_thread`: 30 lượt dài, prompt của Advanced < 1/2 prompt của Baseline.

**Lỗi đã tìm và sửa:** lần chạy benchmark đầu tiên, câu trả lời nghề nghiệp ra "sang MLOps engineer". Lý do là regex nghề lấy luôn từ "sang" (chữ Việt nhưng không có dấu) làm từ bổ nghĩa. Ngoài ra câu "đây là phần sinh viên học được..." bị hiểu thành nghề = "sinh viên". Cách sửa: loại "sang/cho/là/làm..." khỏi phần từ bổ nghĩa, và bắt buộc nghề phải đứng ngay sau "làm / là / nghề / sang". Sau khi sửa, recall Standard tăng từ 0.964 lên 1.000 và cả 51 test vẫn pass.

## Bonus và tự đánh giá

- Điểm bắt buộc tự đánh giá: 98/100 (C1: 5/5, C2: 8/10, C3: 15/15, C4: 10/10, C5: 15/15, C6: 10/10, C7: 10/10, C8: 10/10, C9: 5/5, C10: 10/10). C2 còn hạn chế khi hai user ID chỉ khác chữ hoa/thường trên Windows.
- Bonus: không thực hiện, 0/10 (B1: 0/3, B2: 0/3, B3: 0/4).

## AI, tài liệu tham khảo và khó khăn

- **Công cụ AI**: Claude (Claude Code) hỗ trợ đọc đề, gợi ý cấu trúc code cho `memory_store.py`, hai agent, benchmark và test cá nhân. Em tự chạy toàn bộ test và benchmark trên máy, đọc lại từng hàm, đối chiếu file `User.md` và summary để kiểm chứng.
- **Tài liệu**: `docs/contracts.md`, `docs/student_guide.md`, `docs/CHECKPOINTS.md`, helper `vi_text.py`.
- **Khó khăn**: phân biệt correction với nhiễu (nơi đi họp, câu đùa, câu "nếu sau này mình nhắc lại Đà Nẵng..."), và giữ style "3 bullet" khi người dùng nhắc style nhiều lần với cách nói khác nhau. Mình xử lý bằng cách tách style thành nhiều khía cạnh và xét địa danh theo từng mệnh đề.
