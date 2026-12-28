"""独立临时库。仅零金额夹具放宽实付约束，不改 commerce-v1。"""
from contextlib import closing
import sqlite3

from ..resource.commerce import DDL, initialize_commerce, audit


def build(path):
    """构造基础、拆分、同额、跨月、空月零额、并列和复购快照。"""
    initialize_commerce(path)
    paths = {}
    for kind in ("split", "equal", "cross", "zero", "tie", "repeat"):
        file = paths[kind] = path.with_name(kind+".db")
        with closing(sqlite3.connect(file)) as db, db:
            db.executescript(DDL.replace("paid_cents>0", "paid_cents>=0") if kind=="zero" else DDL)
            db.execute("PRAGMA user_version=1")
            db.executemany("INSERT INTO users VALUES (?, '2024-01-01', ?)", [(1,"华北"),(2,"华南")])
            db.executescript("""
                INSERT INTO categories VALUES (1,'甲'),(2,'乙');
                INSERT INTO products VALUES (1,1,'商品 A'),(2,2,'商品 B'),(3,1,'商品 C');
            """)
            for m in range(1,13):
                if kind=="zero" and m in (3,11):
                    continue
                for n in (1,2):
                    oid = 2*m+n
                    paid = 0 if kind=="zero" else 6000 if kind in ("tie","equal") else 1000*m+n
                    day = f"2025-{m:02}-28"
                    uid = 1 if kind=="repeat" else n
                    db.execute("INSERT INTO orders VALUES (?,?,?,?)", (oid,uid,day,paid))
                    db.execute("INSERT INTO order_items VALUES (?,?,?,?,?)",
                               (oid,oid,n,1 if kind=="tie" else n,paid))
                    if n==1 and kind in ("cross","split","equal"):
                        date = f"{2025+m//12}-{m%12+1:02}-01" if kind=="cross" else day
                        for j in range(2 if kind=="split" else 1):
                            db.execute("INSERT INTO refunds VALUES (?,?,?,?,?)", (oid*2+j,oid,oid,100,date))
            audit(db)
    return paths
