# START_BRIEF SB-20261225-03 — hoàn thiện Supervisor (người duyệt: chủ dự án, 2026-12-25)
[MỤC TIÊU]
- Hoàn thiện 4 phần còn thiếu của Supervisor, làm tiếp trên bản đã dựng, không viết lại.
- Giao việc ngay, không hỏi lại mục tiêu; chỉ dừng khi có PUSHBACK_ALERT hoặc xung đột với brief.
- (1) Khu SUPERVISOR trên agent-top: trạng thái kết nối, brief đang chạy, WAITING_HUMAN_APPROVAL, mã brief_id/alert_id.
- (2) Dặn CoS: START_BRIEF đã duyệt thì giao ngay; gặp PUSHBACK_ALERT thì dừng chờ chủ dự án.
- (3) skill_hub/ có skill thật (<50 dòng) để Eggbot nạp 1 skill mỗi việc vào Dynamic Tail.
- (4) PUSHBACK_ALERT báo đỏ trên board và vào thẳng hội thoại Supervisor; alert ghi brief_id, role, job.
[PHẠM VI CODE/DATA]
- Nền: /mnt/second_drive/Agent_system_wt_cachesafe (chưa commit, detached 3d89c34). Đọc docs/SUPERVISOR_LINK.md trước.
- Đã có, không làm lại: nhận brief qua inbox/, ghi pushback ra outbox/, nạp 1 skill dưới marker; tests/observe 2036 pass.
- Thiếu: chưa có màn hình, chưa có id; pushback thường vẫn hiện "done" (_whub.py:54, _winboard.py:414).
- Bước 0: trong worktree đó tạo nhánh feat/supervisor/base, commit phần đang dở, rồi merge fix/reingest-crash-eggbot-tail.
- Chỉ bắt đầu bước 0 sau khi phiên "caveman ultra mode" báo đã commit xong nhánh fix (hỏi nó hoặc xem git log).
- Conflict dự kiến: _wegg.py (3 chỗ). Giữ _tail của worktree; skill mặc định theo role lấy từ bản nhánh fix.
- skill_hub: chép lead/researcher/reviewer/worker từ nhánh fix; không chép trace_footer.md (Eggbot sẽ coi là skill).
- File chính: agent_system/observe/{_wsuper,_wtail,_wpool,_wegg,_wteam,_winlive,_whub,_winboard,_wintop}.py, tests/observe/.
[RÀNG BUỘC KỸ THUẬT]
- Supervisor: phiên Claude Code riêng do agent-top mở, thư mục rỗng, `--tools "" --strict-mcp-config` (không `--bare`).
- Supervisor zero-contact repo và Data Pool; chỉ nhớ brief_id/alert_id.
- Brief chỉ đi khi chủ dự án bấm Approve trên agent-top. Đây là chốt chống giả mạo, tạm thay quyết định uid riêng 24/12.
- Supervisor được gọi Lead đứng ngoài khi cần: nó không có công cụ, nên chỉ xuất brief cho Lead, agent-top chuyển sau Approve.
- builder và researcher giữ tách biệt, giao thức phi vai trò, nạp 1 skill/việc; không thêm role mới; Reviewer hậu kiểm.
- Static Head = nguyên văn brief; nội dung động nằm dưới marker. Trần: skill 49 dòng, dynamic 50, pushback 39.
- Che secret; không --confirm, --force, không gọi flow_plan_approve.
- Intake đang tắt trên máy này (không có /etc/agent-top); luồng A phải chạy được mà không cần uid supervisor.
- Nếu cho brief đi thẳng vào role: sửa lỗ Esc ở _winlive.py:320-326 (không gọi fate, brief bị kẹt).
- Không merge vào checkout chính /mnt/second_drive/Agent_system, không push: hook Eggbot chạy thẳng từ cây đó cho mọi phiên.
- Zero runtime deps, Python >=3.14, stdlib curses; không sửa ~/.claude/settings.json.
- Commit theo game-git-workflow, không thêm dòng ghi công AI.
- Mở rộng file hiện có trước khi thêm module; không thêm trạng thái/config không được yêu cầu.
[TIÊU CHÍ NGHIỆM THU]
- tests/observe xanh trọn bộ; mỗi phần (1)-(4) có ít nhất 1 test fail nếu logic hỏng.
- python scripts/check_static.py thoát 0.
- Brief chưa bấm Approve thì không tới CoS; Deny thì bỏ, có test.
- Pushback thường (<=39 dòng) hiện đỏ trên board và xuất hiện trong hội thoại Supervisor.
- 2 lỗi còn lại được sửa: kill cứng gửi lại brief; exit code khác 0 báo sai "pushback quá dài".
- team.json cũ vẫn nạp được; câu "Ask the user if the goal is unclear" không áp cho START_BRIEF đã duyệt (cả bản trong team.json).
- Báo cáo <=50 dòng: nhánh, commit, file:line, kết quả test, phần [VERIFY].
[PHẢN BIỆN]
- Brief sai với code hoặc mâu thuẫn: dừng, gửi <=39 dòng [vấn đề] -> [bằng chứng file:line] -> [đề xuất].
- Gửi bằng SendMessage tới "caveman ultra mode [60392e]"; không gửi được thì đưa chủ dự án dán vào phiên đó.
