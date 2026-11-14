# NewsLens-AI Production Deployment Runbook

> [!CAUTION]
> **OPERATIONAL SAFETY NOTICE**: The commands in this runbook target **production** datastores (`newslens`, `article_chunks`/`article_chunks_v2`, `newslens-pages`/`newslens-originals`). These commands MUST be executed manually by an authorized operations engineer with change-control approval. Autonomous agents are strictly prohibited from running these commands against production environments.

---

## 1. Step 1: Pre-Deployment Full Backups (Mandatory Before Any Change)

Before executing any migration or backfill, take complete point-in-time snapshots across all stateful datastores:

### 1.1 MySQL Full Database Dump
```bash
# Capture full schema and data with transactional consistency
mysqldump -h localhost -P 3306 -u root -p \
  --single-transaction \
  --routines \
  --triggers \
  --databases newslens > /backups/newslens_pre_phase4_$(date +%Y%m%d_%H%M%S).sql
```

### 1.2 Qdrant Vector Collection Snapshots
```bash
# Snapshot both active and legacy vector collections via Qdrant REST API
curl -X POST "http://localhost:6333/collections/article_chunks/snapshots"
curl -X POST "http://localhost:6333/collections/article_chunks_v2/snapshots"

# Download snapshot archive files to backup storage
SNAPSHOT_DIR="/backups/qdrant_$(date +%Y%m%d_%H%M%S)"
mkdir -p "${SNAPSHOT_DIR}"
# List snapshots and download latest .snapshot files
curl -s "http://localhost:6333/collections/article_chunks_v2/snapshots" | jq .
```

### 1.3 MinIO / Object Store Versioning & Export
```bash
# Verify MinIO bucket versioning is ENABLED
mc version info local/newslens-pages
mc version info local/newslens-originals

# Alternatively, mirror object store to cold storage backup location
mc mirror --overwrite local/newslens-pages /backups/minio/newslens-pages-backup/
mc mirror --overwrite local/newslens-originals /backups/minio/newslens-originals-backup/
```

---

## 2. Step 2: Database Schema Migrations (`alembic upgrade head`)

Execute Alembic migrations in forward sequence to update the production MySQL schema:

### 2.1 Applied Revision Chain
- **`001_initial_schema.py`**: Base schema (newspapers, issues, pages, articles, photos, tables).
- **`002_add_qdrant_point_id.py`**: Vector point linkage.
- **`003_add_article_fulltext.py`**: Fulltext search indexes (`ft_articles_headline_text`).
- **`004_add_folio_number.py`**: Printed folio detection column.
- **`005_add_needs_review_boolean_to_issues.py`**: Dedicated boolean review flag on `issues` table (`server_default=0`).
- **`006_align_article_type_and_indexes.py`**: Aligns `article_type` ENUM to all 16 canonical types, establishes composite indexes (`ix_articles_prominence`, `ix_article_pages_article_page`, `ix_issues_newspaper_date`), and resolves drift.

### 2.2 Execution
```bash
cd backend

# Verify migration history and current head
.venv/bin/alembic history --verbose
.venv/bin/alembic current

# Apply migrations up to head
.venv/bin/alembic upgrade head

# Verify zero drift remains between SQLAlchemy models and production database
.venv/bin/alembic check
```

---

## 3. Step 3: Qdrant Payload Backfill (Zero Paid API Calls)

Backfills metadata payload fields (`category`, `section`, `author`, `location`, `newspaper_id`, `is_front_page`, `prominence_score`) from authoritative MySQL records into Qdrant vector points, and registers payload schema indexes:

```bash
cd backend

# 1. Dry Run First (verifies MySQL connectivity and point mappings without mutating points)
.venv/bin/reindex-qdrant --dry-run

# 2. Production Batch Execution
.venv/bin/reindex-qdrant --batch-size 100
```

---

## 4. Step 4: Storage Invariants Verification on Production

Verify that all production issues satisfy full relational and object integrity invariants across MySQL, Qdrant, and MinIO:

```bash
cd backend

# Verify all production issues
.venv/bin/python3 scripts/check_storage_invariants.py --all
```

**Passing Criteria:**
- `non_ad_chunks >= 1` for all non-advertisement articles.
- `advertisement_chunks == 0` (zero vector pollution from ads).
- `photo_bboxes_valid`: All bounding boxes within `[0.0, 0.0, width, height]` and positive dimensions.
- `minio_keys_reachable`: 100% of stored page PNGs and cropped photo objects exist in MinIO.
- `qdrant_orphans == 0`: Zero vector points referencing deleted article IDs.

---

## 5. Step 5: Rollback Procedure (In Case of Deployment Incident)

If an anomaly occurs during deployment, follow the emergency rollback sequence:

### 5.1 Rollback Database Migrations
```bash
cd backend

# Downgrade revision 006
.venv/bin/alembic downgrade -1

# If necessary, downgrade revision 005
.venv/bin/alembic downgrade -1
```

### 5.2 Restore MySQL from Pre-Deployment Dump (Worst-Case)
```bash
mysql -h localhost -P 3306 -u root -p newslens < /backups/newslens_pre_phase4_*.sql
```

### 5.3 Restore Qdrant Vector Collection Snapshots
```bash
# Recover from snapshot archive
curl -X POST "http://localhost:6333/collections/article_chunks_v2/snapshots/upload" \
  -H "Content-Type:multipart/form-data" \
  -F "snapshot=@/backups/qdrant_*/article_chunks_v2.snapshot"
```

### 5.4 Revert Application Container Deployments
```bash
# Rollback container image tags to prior production SHA
docker compose -f docker-compose.prod.yml down
# Update image tag to pre-deployment SHA in docker-compose.prod.yml
docker compose -f docker-compose.prod.yml up -d
```
