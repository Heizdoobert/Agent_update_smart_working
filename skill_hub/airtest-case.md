# airtest-case | builder | viết hoặc sửa test case, page object, cheat | Test/**/*.air pixon/pages/
## Kích hoạt
- Viết, sửa case Airtest trong AutoRebase (`Test/<Suite>/<name>.air/`). Chi tiết: `.claude/skills/{test-case-authoring,page-object-api,cheat-api,level-result-control}/SKILL.md`.
## Thực thi
- Phạm vi: đúng brief; không thêm file, tính năng, config ngoài brief.
- Cấm tự thêm `--force`, `--confirm`.
- Brief sai, thiếu ở chỗ quan trọng: bỏ phần sai, không đoán, báo `PUSHBACK_ALERT`. Sai chi tiết: vẫn làm, nêu ra.
- `.air` cùng tên file `.py`; đủ `params.json` và `params.defaults.json`.
- Mọi thao tác qua `run_step`; `teardown_app(__file__)` trong `finally`.
- Nhiều hàm trả False im lặng (cheat, booster): kiểm giá trị trả về rồi mới tin bước xanh.
- Vào màn chơi rồi mới ép thắng/thua; `set_autoplay(False)` trước mọi lệnh khác (nó đặt lại heart=5).
- `pixon/` là bản sống; luồng case do tester đưa, không tự nghĩ yêu cầu.
## Cấm
- `BaseTestCase` (không tồn tại); sửa `dagster/pixon`; đặt tên `test_*.py`.
- Nới hoặc xoá assert; xoá data game nếu brief không ghi rõ case cần cài mới.
## Xong khi
- `python3 -m compileall -q Test/ pixon/` im lặng.
- Báo rõ đã chạy trên máy/emulator hay chưa.
