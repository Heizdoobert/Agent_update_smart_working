# flow-engine | ops | task:[...], flow-task, flow_plan, approve, worktree | plans/ flow_engine/
## Kích hoạt
- Tin nhắn `task:[...]` hoặc làm việc với flow-task, plan. Việc tí hon (typo, câu hỏi): làm thẳng.
## Thực thi
- Phạm vi: đúng brief; không thêm file, tính năng, config ngoài brief.
- Cấm tự thêm `--force`, `--confirm`.
- Brief sai, thiếu hoặc mâu thuẫn với code/data: dừng, không đoán; báo theo giao thức `PUSHBACK_ALERT`.
- Recall: `agent_memory_search`, `agent_memory_recipe_get`, `agent_scan`.
- Interview: `flow-task interview-step "<goal>" [--qa qa.json] --model <id>`; hỏi từng câu; chỉ "yes" rõ ràng mới tính.
- Plan: `flow_plan_create` hoặc `flow-task plan "<goal>" --model <id>` (`--brief <file> --confirmed` chỉ sau khi người dùng xác nhận).
- Đưa plan rồi DỪNG chờ duyệt; chỉ người dùng tự approve từ tty.
- Chạy sau khi `flow_plan_status` báo approved; hỏi thưa. Xem thêm `flow-task where`, `recover`, `clean`.
- Cuối: đưa `plans/<id>/report.md` và branch `flow/<id>`; giữ nguyên MỘT PHẦN, THIẾU, NO-GO.
## Cấm
- Agent gọi `flow_plan_approve` hoặc `flow-task approve`; giả tty.
- Merge vào branch người dùng khi chưa được yêu cầu.
## Xong khi
- Report đủ việc làm, file, lý do, bằng chứng; bước fail có bằng chứng.
