# START_BRIEF SB-20261225-04 — skill_hub 15 file + định tuyến (chủ dự án đã duyệt, 2026-12-25)
[MỤC TIÊU]
- Nâng skill_hub/ từ 5 lên 15 file, Eggbot chọn đúng 1 skill mỗi job theo Routing Metadata.
- Giao ngay, không hỏi lại mục tiêu; dừng khi có PUSHBACK_ALERT hoặc brief lệch code.
- Chạy sau hoặc song song SB-20261225-03, cùng nhánh feat/supervisor/base.
[PHẠM VI CODE/DATA]
- Chỉ trong /mnt/second_drive/Agent_system_wt_cachesafe.
- Đọc trước: /home/alexheiz/.claude/jobs/cec8d29d/SKILL_HUB_PLAN.md (bảng file, nguồn, source_map).
- File mới: task-split, root-cause, git-flow, release-hotfix, flow-engine.
- File mới: airtest-case, airtest-triage, tracking-check, apk-reverse, ops-guard.
- Mở rộng: code-mutation (+worker.md), review-gate (+reviewer.md), deep-recon (+researcher.md).
- Giữ: rag-graph-ops, pushback-protocol. Gộp lead.md vào task-split; không đưa trace_footer.md thành skill.
- Code: agent_system/observe/_wtail.py, _wegg.py, pyproject.toml (đóng gói skill_hub), tests/observe/.
- Bảng nguồn: skill_hub/SOURCE_MAP.md (viết hoa, để không bị mời như skill).
- File gốc ở ~/.claude, repo khác: chỉ đọc, không sửa, không xóa.
- Hiện trạng: Eggbot chỉ thấy tên file; tên skill sai gây SkillError và mất toàn bộ ghi chú (xem SKILL_HUB_PLAN.md mục 3).
[RÀNG BUỘC KỸ THUẬT]
- Mỗi file < 45 dòng, <= 4000 ký tự, gạch đầu dòng: kích hoạt, thực thi, cấm, tiêu chí xong.
- Routing Metadata (role, từ khóa, mẫu file) phải được code đọc; dùng stdlib, không thêm dependency.
- Đúng 1 skill/job: skill chuyên môn THAY skill mặc định của role.
- Tên skill sai hoặc bọc backtick: bỏ qua skill, KHÔNG làm mất ghi chú của Eggbot. SKILL: none thì không nạp.
- Mỗi file mới mang 3 dòng lõi: đúng phạm vi; cấm --force/--confirm; pushback khi sai dữ liệu.
- Mặc định: builder=code-mutation, researcher=deep-recon, reviewer=review-gate, lead=task-split.
- Model viết code khó: Sonnet. Sửa lỗi tối đa 2 lần; 3 lần chỉ cho thao tác tìm/chạm màn hình.
- Cấm xóa data game khi test, trừ khi brief ghi rõ case cần cài mới.
- flow-engine: agent không bao giờ gọi flow_plan_approve hay flow-task approve; chỉ người dùng.
- code-mutation: scripts/test_core.sh chỉ chạy khi repo có file đó; không có thì chạy test của repo.
- ops-guard: k8s chỉ qua bastion; không in secret. Không chép secret hay token vào skill.
- Viết flow-engine chỉ sau khi phiên "caveman ultra mode" báo đã sửa xong closed-loop-task-engine gốc.
- Conflict _wegg.py khi merge: giữ hành vi của brief này, không nới hay xóa assertion để test xanh.
- Không push, không merge vào checkout chính; commit theo game-git-workflow, không ghi công AI.
[TIÊU CHÍ NGHIỆM THU]
- 15 file nạp được qua _wtail; test kiểm số dòng, ký tự, tên, metadata của cả 15.
- Test định tuyến: ít nhất 1 job mẫu mỗi role chọn đúng file; tên sai không làm mất ghi chú.
- SOURCE_MAP.md không nằm trong danh sách skill.
- tests/observe xanh; python scripts/check_static.py thoát 0 (dùng .venv của checkout chính).
- Skill airtest/tracking/apk ghi đúng lệnh và đường dẫn có thật; chưa kiểm được thì đánh dấu [VERIFY] trong báo cáo.
- Báo cáo <= 50 dòng: commit, file:line, kết quả test, phần [VERIFY].
- Không dọn 8 symlink hỏng: phiên điều phối làm sau khi nghiệm thu.
[PHẢN BIỆN]
- Lệch hoặc mâu thuẫn: gửi <= 39 dòng [vấn đề] -> [bằng chứng file:line] -> [đề xuất] về "caveman ultra mode [60392e]".
