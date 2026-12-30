# release-hotfix | ops | release, tag, hotfix, LFS, .meta | release/* .gitattributes
## Kích hoạt
- Cắt release, gắn tag, sửa lỗi bản đang trên store, file LFS.
## Thực thi
- Phạm vi: đúng brief; không thêm file, tính năng, config ngoài brief.
- Cấm tự thêm `--force`, `--confirm`.
- Brief sai, thiếu hoặc mâu thuẫn với code/data: dừng, không đoán; báo theo giao thức `PUSHBACK_ALERT`.
- `release/<major.minor>` cắt từ `main` khi nộp store; sau đó chỉ nhận fix.
- Hotfix: `fix/<name>` từ `release/x.y`, commit `fix(scope): ...`, PR vào `release/x.y`, ghi link bug và tag sẽ tạo.
- Sau merge và tag: PR `chore(release): merge release/<major.minor> into main` bằng merge commit.
- Lỗi cần sửa khác trên `main`: đề xuất `fix/<name>` riêng từ `main`.
- Tag `v<version>+<build>` (vd. `v1.4.0+152`).
- Binary phải ở Git LFS (kiểm `.gitattributes`, `git lfs locks`); `.meta` commit cùng asset.
## Cấm
- Tạo hoặc push tag khi chưa được yêu cầu; dời, xoá tag.
- Đưa feature vào release; squash khi merge ngược.
- `git lfs unlock --force`; commit `Library/`, `Temp/`, `Obj/`, build output.
## Xong khi
- `git log main..release/x.y` không in gì.
