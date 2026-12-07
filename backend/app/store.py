"""Durable module records; a write transaction holds its snapshot through validation.

一个事务可以同时读取并写回多个模块。跨模块的派生记录（诊断预测、告警策略、
人工研判）必须和来源参数在同一个事务里落库，避免登记回执成功而关联记录丢失。
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 事务期间保存 {module: records} 的可变快照，退出事务时统一写回。
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        """开启（或复用）一个写事务，并登记要读写的模块。"""
        active = self.active.get()
        if active is not None:
            # 嵌套调用沿用外层事务，模块加入同一份快照。
            db, records = active
            if module not in records:
                records[module] = self.read(db, module)
            yield
            return

        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            records: dict[str, list] = {}
            token = self.active.set((db, records))
            try:
                records[module] = self.read(db, module)
                yield
                for name, rows in records.items():
                    db.execute(
                        "UPDATE modules SET records=? WHERE name=?",
                        (json.dumps(rows, ensure_ascii=False), name),
                    )
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, records = active
            if module not in records:
                # 事务内首次访问其他模块：读入快照，后续修改会随事务一起写回。
                records[module] = self.read(db, module)
            return records[module]
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
