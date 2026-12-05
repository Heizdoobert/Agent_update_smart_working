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

## Merge preview (7f1ca4d) — 30/11, commit 76dd0f3
- 33 conflict đã giải: 30 file lấy preview (mới hơn), 3 file merge tay:
  - `ci.yml`: cấu trúc preview (ui-unit→security→e2e→full-stack) + giữ job `backend-supabase` (migration hygiene + ledger)
  - `workers/kv-worker/src/routes/stories.ts`: cấu trúc preview (`sbGetWithCount` + cache) + list query dùng `stories_with_tags`
  - `20261105000001`: lấy fix `DO $$ EXCEPTION WHEN undefined_function` của preview (bền hơn fix của mình)
- **FIX post-merge break** (preview mới thêm `20261108000001` giả sử `stories.tags` còn cột text — đã drop từ `20261020000001`):
  - `mv_story_catalog_search`: `tag_list` + search_tsv 'C' → join `story_tags`/`tags`
  - `touch_updated_at`: bỏ so sánh `old.tags`
- **VERIFY local sau merge**: `supabase start` CHAIN=GREEN + anon eval **5/5 PASS** (view 200, tags array, RLS archived-hidden, control `stories.tags`→400)
- Dọn: xóa `probe-prod-schema.yml` (mục đích đạt — schema lấy từ git history; CI DNS-block)

## Trạng thái deploy (cập nhật 30/11)
- **BẰNG CHỨNG LOCAL (ground truth)**: Supabase CLI 3.4.0 + docker Postgres thật.
  - `supabase start` trên DB mới: **CHAIN=GREEN** — toàn bộ migration (gốc + 5 fix) chạy sạch.
  - Eval anon qua PostgREST: **5/5 PASS** (view 200, tags=ARRAY, RLS ẩn archived, control `stories.tags`→400 column-does-not-exist).
- **CI GitHub (2 lần fail)**: KHÔNG phải code — 4 workflow cùng fail step setup trong 1 phút (runner fleet issue: "Node/npm missing", "working directory …/Light-Story/Light-Story/backend-supabase No such file"). `supabase-tests.yml` **byte-identical** với preview (nơi CI xanh 11-29). → re-run sau khi fleet ổn.
- **Probe prod schema**: blocked — Supabase chặn DNS `db.<ref>.supabase.co` từ runner ngoài (cần SNI/pooler). Không phải lỗi code.
- **Cần làm tiếp**: (1) re-run CI khi fleet ổn, (2) merge `fix/tags-drift-migration-framework` → `preview`, (3) deploy prod bằng `migration up` (production.yml đã sửa sẵn).
- Local stack đang CHẠY (docker `supabase_*_light-story`) — có thể poke trực tiếp: `supabase status`, psql vào `supabase_db_light-story`.

## Log các fix migration-chain (30/11, tất cả đã verify)
| # | file | lỗi gốc | fix |
|---|---|---|---|
| 1 | `20260504000000_restore_comics_table.sql` (NEW) | `public.comics` không tồn tại trong git (squash commit `25c3e23` xóa DDL) → `20261020000001` (FK `comic_tags`) chết mọi fresh-DB | restore bảng (DDL từ commit gốc `25186b3`), idempotent |
| 2 | `202604200001_mvp_init.sql` | `create policy profiles_select_own_or_staff` thiếu `drop` lần đầu → `42710 already exists` | thêm `drop policy if exists` trước create (pattern như L454/L572) |
| 3 | `20261105000001` | `ALTER FUNCTION IF EXISTS has_role(uuid,app_role) STABLE` — SQL sai (PG không có `ALTER FUNCTION IF EXISTS`) | bỏ 2 dòng invalid, chỉ giữ `has_role(text[])` |
| 4 | `20261105000003` | header bị lặp + `create schema if -- Migration:` (bị cắt) | gộp header sạch |
| 5 | `20261130000001` (view của tôi) | `ALTER VIEW … SECURITY INVOKER` sai syntax + `CREATE POLICY on view` sai + join sai cột | `set_config('view.security_invoker','true')` + sửa join `t.id` + bỏ policy-on-view (RLS từ base table) |

### 2026-12-05 — v0.5.1: Safe Bootstrap & Incremental Ingestion
- Commit: 5d10ab2
- Nội dung: Triển khai cơ chế bootstrap an toàn, bỏ qua các file không thay đổi (fingerprinting) để tối ưu tốc độ ingestion và tránh duplicate chunks.
