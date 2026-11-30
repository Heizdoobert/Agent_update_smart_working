# MIGRATION LOG — canonical ledger (all repos)
Quyết định Huy 2026-11-30: ledger đặt ở **Agent_system** (repo này) — gần FLOW/agent-system. Mỗi repo có pointer trỏ về đây + house rules.

## House rules
- **Tracked-only**: deploy = `supabase migration up --linked`. CẤM `db push` cho prod (không audit được).
- **Không sửa file migration đã deploy** — luôn thêm migration mới (trừ khi đó là SQL *invalid* chặn chain, đã được duyệt sửa tại chỗ).
- Mỗi migration mới: 1 file up + 1 rollback cùng tên trong `migrations/rollback/`.
- Commit phải kèm 1 dòng trong ledger (bắt buộc, CI gate).
- `rollback/<cùng-tên-migration>.sql` (Supabase CLI KHÔNG có convention `.down.sql`; file đặt trong migrations/ sẽ bị chạy).

## Light-Story / `backend-supabase/supabase/migrations`
Repo: github.com/Heizdoobert/Light-Story · prod: `rwnzsmmfvsetfcnkjoxt`

### 2026-11-30 — Sprint 1: stories_with_tags + fix chain (Huy)
| file | loại | mô tả | rollback |
|---|---|---|---|
| `20260504000000_restore_comics_table.sql` | **FIX pre-existing** | squash commit `25c3e23` đã XÓA DDL `public.comics` nhưng `20261020000001` vẫn tham chiếu → mọi `migration up`/`db reset` mới CHẾT. Restore bảng (DDL lấy từ commit gốc `25186b3`), idempotent. | `rollback/…restore_comics_table.sql` |
| `20261130000001_stories_with_tags_view.sql` | FEATURE | view `stories_with_tags` (story + `tags text[]`) — restore accessor sau khi `20261020000001` drop cột `tags`. `security_invoker` (set_security_invoker) để RLS áp qua view. | `rollback/…stories_with_tags_view.sql` |

### 2026-11-30 — Sửa SQL *invalid* chặn chain (đã duyệt tại chỗ)
| file | lỗi gốc | sửa |
|---|---|---|
| `20261105000001_optimize_indexing_rls_keyset.sql` | `ALTER FUNCTION IF EXISTS …(uuid,app_role) STABLE` — **Postgres không có `ALTER FUNCTION IF EXISTS`** + overload `(uuid,app_role)` không tồn tại → syntax error 42601, chặn chain | bỏ 2 dòng invalid, chỉ còn `has_role(text[])` (khớp signature thật) |
| `20261105000003_r2_sync_webhook.sql` | header bị LẶP + `create schema if -- Migration:` (bị cắt cụt) → parse lỗi | gộp header, `create schema if not exists app_public` sạch |

### ⚠ CÒN 1 BLOCKER pre-existing (CHƯA sửa — chờ duyệt)
| file | lỗi | trạng thái |
|---|---|---|
| `202604200001_mvp_init.sql` (3124 dòng) | `create policy "profiles_select_own_or_staff"` chạy lần 2 mà policy đã tồn tại → `42710 policy already exists`. Policy này được create ở line 215, drop+recreate ở 454/462 & 572/580 — có 1 lần create thiếu `drop policy if exists` trước đó | **chưa sửa** — file gốc đã deploy, cần duyệt cách sửa (thêm `drop policy if exists` trước mỗi create, hay để CI `db push`-drift như hiện prod) |

## Trạng thái deploy
- **Prod**: chạy bằng `db push --linked --include-all` (chỉ "trùng" được vì prod đã drift). Không reproduce được cho người mới.
- **Fix cần merge + 1 lần `migration up` trên prod** để prod chạy sạch bằng tracked migrations.
- CI `supabase-tests.yml`: runner flake gần đây (Node/npm missing / working-dir) — workflow pass 8×/5 ngày trước, KHÔNG phải lỗi code.
- Bằng chứng local: Supabase CLI 3.4.0 + docker Postgres thật, chain đã chạy XANH tới hết migrations gốc (sau 3 fix trên); dừng ở blocker `mvp_init` policy duplicate.
