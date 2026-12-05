# AI-Enabled L&D Competency Pipeline — Member 2: Data Ingestion & Storage

Strictly scoped Task 2 implementation covering **all 27 enterprise sources (`DS01`–`DS27`)**, the **4 required employee scenarios (`EMP101`–`EMP104`)**, the **canonical common schema (`schemas/common_schema_dictionary.json`)**, and the **team-mandated tech stack**:
- **Data Processing**: **Pandas**
- **Bronze Storage**: **JSON (JSONL) + CSV** (`storage/bronze/`)
- **Silver Storage**: **Apache Parquet** (`storage/silver/parquet/*.parquet`)
- **OLTP Database**: **SQLite** WAL (`storage/oltp/oltp_operational.db`) — Schema + CRUD
- **OLAP Database**: **DuckDB** (`storage/olap/olap_warehouse.duckdb`) — Star Schema
- **Vector Database**: **ChromaDB** (`storage/vector_store/chroma_db/`)

## Quickstart Commands (Portable)

```powershell
# From the project root
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

$env:PYTHONPATH="."

python -m compileall -q src tests
python src/demo_member2.py
python -m unittest discover -s tests -v
```

On Linux/macOS:
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export PYTHONPATH=.
python3 src/demo_member2.py
python3 -m unittest discover -s tests -v
```

## Documentation
- [Storage Architecture & Diagrams](storage_architecture.md)
- [Team Handoff Guide](handoff_guide.md)
- [Common Schema Dictionary](../schemas/common_schema_dictionary.json)
