"""commerce-v1 合成数据。固定样本和批量生成共享约束，金额均为分。"""
from calendar import monthrange
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from random import Random
import sqlite3

VERSION = "commerce-v1"
LAST_COMPLETE_MONTH = "2025-12"
DDL = """
CREATE TABLE users(id INTEGER PRIMARY KEY, registered_day TEXT NOT NULL, region TEXT NOT NULL);
CREATE TABLE categories(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL);
CREATE TABLE products(id INTEGER PRIMARY KEY, category_id INTEGER NOT NULL REFERENCES categories,
                      name TEXT UNIQUE NOT NULL);
CREATE TABLE orders(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users,
                    day TEXT NOT NULL, paid_cents INTEGER NOT NULL CHECK(paid_cents>0));
CREATE TABLE order_items(id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL REFERENCES orders,
    product_id INTEGER NOT NULL REFERENCES products, quantity INTEGER NOT NULL CHECK(quantity>0),
    paid_cents INTEGER NOT NULL CHECK(paid_cents>0), UNIQUE(order_id,id));
CREATE TABLE refunds(id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL REFERENCES orders,
    item_id INTEGER NOT NULL, cents INTEGER NOT NULL CHECK(cents>0), refund_day TEXT NOT NULL,
    FOREIGN KEY(order_id,item_id) REFERENCES order_items(order_id,id));
CREATE INDEX orders_day ON orders(day);
CREATE INDEX orders_user ON orders(user_id);
CREATE INDEX items_product ON order_items(product_id);
CREATE INDEX refunds_item ON refunds(item_id);
CREATE INDEX refunds_order ON refunds(order_id);
CREATE INDEX products_category ON products(category_id);
"""


def _rows(seed, sample):
    rng = Random(seed)
    users = [(i, "2024-12-01", ("华东", "华南", "华北")[i % 3]) for i in range(1, 3 if sample else 501)]
    categories = [(1, "家居"), (2, "数码"), (3, "运动"), (4, "美妆"), (5, "食品"), (6, "服饰")]
    products = [(i, (i-1) % 6 + 1, "商品 " + (chr(64+i) if i <= 26 else str(i))) for i in range(1, 51)]
    orders, items, refunds = [], [], []

    def add(user, day, lines):
        oid = len(orders) + 1
        orders.append((oid, user, day.isoformat(), sum(line[2] for line in lines)))
        for pid, qty, paid, parts in lines:
            item = len(items) + 1
            items.append((item, oid, pid, qty, paid))
            for offset, cents in enumerate(parts, 1):
                refunds.append((len(refunds)+1, oid, item, cents, (day+timedelta(days=offset)).isoformat()))

    add(1, date(2025, 1, 1), [(1, 2, 6000, [1000, 500]), (2, 1, 4000, [])])
    add(2, date(2025, 1, 31), [(1, 1, 6000, [])])
    if sample:
        categories, products = categories[:2], products[:2]
    else:
        # 1→2 月家居少一单，数码实付不变、退款增加。商品 C/D 同额并列，50 无销量。
        add(1, date(2025, 2, 28), [(1, 1, 6000, []), (2, 1, 4000, [2000])])
        for pid in (3, 4):
            add(pid, date(2025, 2, 1), [(pid, 1, 6000, [])])
        for month in range(1, 13):
            pool = [pid for pid, cat, _ in products if 5 <= pid < 50 and (month > 2 or cat > 2)]
            count = 250 - {1: 2, 2: 3}.get(month, 0)
            for k in range(count):
                last = monthrange(2025, month)[1]
                day = date(2025, month, last if not k else rng.randint(1, last))
                lines = []
                for pid in rng.sample(pool, rng.randint(1, 3)):
                    paid = rng.randrange(1000, 20001)
                    parts = rng.choice([[], [], [], [], [paid//3], [paid//4, paid//5]])
                    lines.append((pid, rng.randint(1, 4), paid, parts))
                add(rng.randint(1, 500), day, lines)
    return dict(users=users, categories=categories, products=products, orders=orders,
                order_items=items, refunds=refunds)


def audit(db):
    """核对外键、逐单实付、退款及三个粒度的净额，失败抛 ValueError。"""
    checks = [
        "PRAGMA foreign_key_check",
        """SELECT o.id FROM orders o LEFT JOIN order_items i ON i.order_id=o.id
           GROUP BY o.id HAVING o.paid_cents<>COALESCE(SUM(i.paid_cents),0)""",
        """SELECT i.id FROM order_items i JOIN refunds r ON r.item_id=i.id
           JOIN orders o ON i.order_id=o.id GROUP BY i.id
           HAVING SUM(r.cents)>i.paid_cents OR MIN(r.refund_day)<o.day""",
    ]
    for name, sql in zip(("关联", "明细实付", "退款"), checks):
        if db.execute(sql).fetchone():
            raise ValueError(f"{name}核对失败")
    paid, start, end = db.execute("SELECT SUM(paid_cents), MIN(day), MAX(day) FROM orders").fetchone()
    refunded = db.execute("SELECT COALESCE(SUM(cents),0) FROM refunds").fetchone()[0]
    net = paid - refunded
    for key in ("p.id", "p.category_id"):
        totals = db.execute(f"""WITH r AS (SELECT item_id,SUM(cents) amount FROM refunds GROUP BY item_id)
            SELECT SUM(i.paid_cents-COALESCE(r.amount,0)) FROM order_items i
            JOIN products p ON p.id=i.product_id LEFT JOIN r ON r.item_id=i.id GROUP BY {key}""")
        if sum(row[0] for row in totals) != net:
            raise ValueError("商品或品类净额不一致")
    return dict(start=start, end=end, paid=paid, refunded=refunded, net=net)


def initialize_commerce(path, *, seed=42, sample=False):
    """生成或复核指定路径。已有库必须逐行一致，版本或参数冲突时拒绝覆盖。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = _rows(seed, sample)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM sqlite_master").fetchone():
            # 逐句执行使建表、插入和核对处于同一事务。
            for statement in DDL.split(";"):
                if statement.strip():
                    db.execute(statement)
            db.execute("PRAGMA user_version=1")
            for table, records in rows.items():
                marks = ",".join("?" for _ in records[0])
                db.executemany(f"INSERT INTO {table} VALUES ({marks})", records)
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("数据版本不匹配")
        for table, records in rows.items():
            if db.execute(f"SELECT * FROM {table} ORDER BY id").fetchall() != records:
                raise ValueError("数据与指定版本、种子或样本不匹配")
        return dict(version=VERSION, last_complete_month="2025-01" if sample else LAST_COMPLETE_MONTH, seed=seed, sample=sample, counts={k: len(v) for k, v in rows.items()},
                    **audit(db))
