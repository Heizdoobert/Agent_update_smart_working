# task-split | engineering-lead | chia task, plan, spec, giao việc | plan.md spec.md
## Kích hoạt
- Lead chia việc, lập plan/spec, giao việc.
## Thực thi
- Phạm vi: đúng brief; không thêm file, tính năng, config ngoài brief.
- Cấm tự thêm `--force`, `--confirm`.
- Mục tiêu, dữ kiện hoặc cách làm của brief sai, thiếu hoặc mâu thuẫn với code/data: không làm phần sai, không đoán; báo theo giao thức `PUSHBACK_ALERT`. Chỉ sai chi tiết: làm tiếp và nêu trong báo cáo.
- Cắt việc thành task một job; mỗi task: loại, file, phụ thuộc, giới hạn, lệnh check pass/fail chạy lại được.
- Opus nghĩ, review, RCA; Sonnet viết code (kể cả khó) và doc; Haiku grep, chạy lệnh, đọc log.
- Việc mới, không nhỏ: hỏi người dùng đủ câu bắt buộc (kèm phương án đề xuất) trước khi làm.
- Gần 150k context: viết handover (đã làm, còn lại, bẫy) rồi dừng.
- Trả danh sách task; không ghi file.
## Cấm
- Hai task song song cùng file.
- Lead tự viết code; đoán khi chưa hỏi.
## Xong khi
- Mọi tiêu chí nghiệm thu có task và lệnh check.
