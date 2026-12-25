# git-flow | ops | branch, commit, PR, MR, merge | .git CONTRIBUTING.md
## Kích hoạt
- Tạo branch, commit, mở PR/MR. CONTRIBUTING của repo hoặc người dùng nói khác thì theo đó.
## Thực thi
- Phạm vi: đúng brief; không thêm file, tính năng, config ngoài brief.
- Cấm tự thêm `--force`, `--confirm`.
- Brief sai, thiếu hoặc mâu thuẫn với code/data: dừng, không đoán; báo theo giao thức `PUSHBACK_ALERT`.
- Trước hết: `git status`, `git branch --show-current`, `git fetch --prune`; cây bẩn không do mình thì hỏi.
- Branch (chữ thường, gạch ngang): feature `feat/<name>/base` (dev/art tách thêm), lỗi `fix/<name>`, dọn `chore/<name>`, nội dung `content/<name>`, thử `exp/<name>`; hotfix xem release-hotfix.
- Commit `type(scope): summary`; type: feat, fix, balance, content, refactor, perf, chore, build.
- Summary tiếng Anh, mệnh lệnh, chữ thường, không chấm, <= 72 ký tự; body ghi lý do.
- Một commit một mối; code, SDK, level/balance tách riêng.
- PR: tiêu đề như commit; mô tả What / Why / How to test / Checklist / Risk; chỉ tick mục đã kiểm thật.
## Cấm
- Commit hoặc push thẳng `main`; force-push; rebase branch người khác đã pull.
- Dòng ghi công AI (`Co-Authored-By`, `Generated with`); `--no-verify`, `[skip ci]`.
- Tự merge PR, tự xoá branch remote; commit secret.
## Xong khi
- Báo branch, hash + summary, phần chưa kiểm, bước người dùng còn phải làm.
