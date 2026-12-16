"""模拟订单对账。运行 python3.12 fixtures/cases/reconcile.py 即可复核。"""

import sqlite3


def main() -> None:
    db = sqlite3.connect(":memory:")
    try:
        db.executescript("""
            CREATE TABLE orders(id INTEGER PRIMARY KEY, gmv INTEGER NOT NULL);
            CREATE TABLE items(order_id INTEGER NOT NULL, sku TEXT NOT NULL);
            INSERT INTO orders VALUES (1,100), (2,100), (3,60), (4,40);
            INSERT INTO items VALUES
                (1,'A'), (1,'B'), (2,'A'), (3,'B'), (3,'C'), (3,'D');
        """)
        baseline = db.execute("""
            SELECT COUNT(*), (SELECT COUNT(*) FROM items), SUM(gmv) FROM orders
        """).fetchone()
        assert baseline == (4, 6, 300)

        rows, inflated, distinct_sum = db.execute("""
            SELECT COUNT(*), SUM(o.gmv), SUM(DISTINCT o.gmv)
            FROM orders o LEFT JOIN items i ON i.order_id = o.id
        """).fetchone()
        assert (rows, inflated, distinct_sum) == (7, 520, 200)

        orders, items, gmv = db.execute("""
            WITH d AS (
                SELECT order_id, COUNT(*) AS n FROM items GROUP BY order_id
            )
            SELECT COUNT(*), COALESCE(SUM(d.n), 0), SUM(o.gmv)
            FROM orders o LEFT JOIN d ON d.order_id = o.id
        """).fetchone()
        assert (orders, items, gmv) == baseline

        excess = db.execute("""
            SELECT o.id, (COUNT(*) - 1) * o.gmv AS extra
            FROM orders o LEFT JOIN items i ON i.order_id = o.id
            GROUP BY o.id, o.gmv HAVING COUNT(*) > 1 ORDER BY o.id
        """).fetchall()
        assert excess == [(1, 100), (3, 120)]
        delta = sum(amount for _, amount in excess)
        assert delta == inflated - gmv == 220

        print(f"直接关联得到 {rows} 行，GMV 为 {inflated} 元")
        detail = "，".join(f"订单 {key} 多计 {amount} 元" for key, amount in excess)
        print(f"{detail}，合计多计 {delta} 元")
        print(f"按金额去重得到 {distinct_sum} 元，漏计 {gmv - distinct_sum} 元")
        print(f"先汇总明细再关联得到 {orders} 笔订单、{items} 条明细，GMV 为 {gmv} 元")
    finally:
        db.close()


if __name__ == "__main__":
    main()
