"""Reflect relational tables into a portable report snapshot using SQLAlchemy."""
import argparse
import datetime
import decimal
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from report_context import quote


def storage_type(column):
    import sqlalchemy as sa
    if isinstance(column.type, (sa.Integer, sa.Boolean)):
        return "INTEGER"
    if isinstance(column.type, sa.Numeric):
        return "REAL"
    if isinstance(column.type, sa.LargeBinary):
        return "BLOB"
    return "TEXT"


def scalar(value):
    if isinstance(value, (datetime.time, datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(value, decimal.Decimal):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bytes)):
        return value
    return str(value)


def snapshot(url, output, schema=None, tables=None, max_rows=100000):
    import sqlalchemy as sa
    if max_rows < 1:
        raise ValueError("Choose a positive per-table row limit.")
    engine = sa.create_engine(url)
    output = Path(output)
    try:
        with tempfile.TemporaryDirectory(dir=output.parent) as directory, engine.connect() as source:
            names = tables or sa.inspect(source).get_table_names(schema=schema)
            if not names:
                raise ValueError("No readable tables in this schema.")
            temp = Path(directory) / "data.db"
            dest = sqlite3.connect(temp)
            try:
                for name in names:
                    table = sa.Table(name, sa.MetaData(), schema=schema, autoload_with=source, resolve_fks=False)
                    columns = ", ".join(f"{quote(c.name)} {storage_type(c)}" for c in table.columns)
                    dest.execute(f"CREATE TABLE {quote(name)} ({columns})")
                    binds = ",".join("?" for _ in table.columns)
                    rows = source.execute(sa.select(table).limit(max_rows + 1))
                    count = 0
                    for batch in rows.partitions(500):
                        count += len(batch)
                        if count > max_rows:
                            raise ValueError(f"{name} exceeds {max_rows} rows. Raise --max-rows or select fewer tables.")
                        dest.executemany(f"INSERT INTO {quote(name)} VALUES ({binds})",
                                         (tuple(map(scalar, row)) for row in batch))
                dest.commit()
            finally:
                dest.close()
            # Publish only complete snapshots and never replace an existing file.
            os.link(temp, output)
    finally:
        engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--schema")
    parser.add_argument("--table", action="append")
    parser.add_argument("--max-rows", type=int, default=100000)
    args = parser.parse_args()
    if not os.environ.get("REPORT_SOURCE_URL"):
        parser.error("Set REPORT_SOURCE_URL to a SQLAlchemy connection URL.")
    snapshot(os.environ["REPORT_SOURCE_URL"], args.output, args.schema, args.table, args.max_rows)
