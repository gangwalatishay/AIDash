"""Generate realistic sample/test spreadsheets (deterministic, seeded).

Usage: python scripts/make_sample_data.py <out_dir> [--rows N]
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import random


def sales_rows(n: int, seed: int = 7):
    rnd = random.Random(seed)
    regions = {"West": 1.3, "East": 1.1, "North": 0.9, "South": 0.7, "Central": 0.5}
    cats = {"Technology": (400, 2500), "Furniture": (150, 1200), "Office Supplies": (10, 120)}
    products = {c: [f"{c[:4].upper()}-{i:03d}" for i in range(1, 16)] for c in cats}
    channels = ["Online", "Retail", "Partner"]
    countries = ["United States", "Canada", "Germany", "United Kingdom", "France", "India", "Japan", "Brazil"]
    start = dt.date(2023, 1, 1)
    for i in range(n):
        d = start + dt.timedelta(days=int(rnd.random() ** 0.8 * 729))
        region = rnd.choices(list(regions), weights=list(regions.values()))[0]
        cat = rnd.choice(list(cats))
        lo, hi = cats[cat]
        units = rnd.randint(1, 12)
        price = round(rnd.uniform(lo, hi), 2)
        growth = 1 + (d - start).days / 729 * 0.35
        revenue = round(units * price * regions[region] * growth, 2)
        cost = round(revenue * rnd.uniform(0.55, 0.8), 2)
        if d.year == 2024 and d.month == 11:
            revenue = round(revenue * 1.9, 2)  # holiday spike
        yield {
            "Order ID": f"ORD-{100000 + i}",
            "Order Date": d,
            "Region": region,
            "Country": rnd.choice(countries),
            "Category": cat,
            "Product": rnd.choice(products[cat]),
            "Channel": rnd.choice(channels),
            "Units": units,
            "Unit Price": price,
            "Revenue": revenue,
            "Cost": cost,
            "Profit": round(revenue - cost, 2),
            "Discount": round(rnd.choice([0, 0, 0, 0.05, 0.1, 0.2]), 2),
        }


def write_sales_xlsx(path: str, n: int) -> None:
    import openpyxl
    from openpyxl.styles import Font

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Q3 Sales"
    ws["A1"] = "ACME Corp — Sales Report"
    ws["A1"].font = Font(bold=True, size=14)
    ws.merge_cells("A1:F1")
    ws["A2"] = "Generated for internal use"
    rows = list(sales_rows(n))
    headers = list(rows[0].keys())
    ws.append([])
    ws.append(headers)  # header on row 4
    for i, r in enumerate(rows):
        ws.append([r[h] for h in headers])
        if i in (5, 17, 40):
            ws.append([None] * len(headers))  # stray empty rows
    for row in ws.iter_rows(min_row=5, min_col=2, max_col=2):
        for c in row:
            c.number_format = "yyyy-mm-dd"
    # second sheet: targets by region
    t = wb.create_sheet("Targets")
    t.append(["Region", "Quarter", "Target Revenue"])
    for region in ["West", "East", "North", "South", "Central"]:
        for q in range(1, 5):
            t.append([region, f"Q{q}", random.Random(hash(region) % 1000 + q).randint(50000, 200000)])
    # third sheet: inventory with subtotal rows and merged category cells
    inv = wb.create_sheet("Inventory")
    inv.append(["Category", "SKU", "Warehouse", "On Hand", "Reorder Level", "Unit Cost"])
    r = 2
    rnd = random.Random(3)
    for cat in ["Technology", "Furniture"]:
        start = r
        total = 0
        for k in range(6):
            q = rnd.randint(0, 400)
            total += q
            inv.append([cat if k == 0 else None, f"{cat[:3].upper()}-{k:03d}", rnd.choice(["NYC", "SFO", "CHI"]),
                        q, 50, round(rnd.uniform(5, 300), 2)])
            r += 1
        inv.merge_cells(start_row=start, start_column=1, end_row=r - 1, end_column=1)
        inv.append(["Subtotal", None, None, total, None, None])
        r += 1
    wb.save(path)


def write_csv(path: str, n: int, messy: bool = False) -> None:
    rows = list(sales_rows(n, seed=11))
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        headers = list(rows[0].keys())
        w.writerow(headers)
        for i, r in enumerate(rows):
            vals = []
            for h in headers:
                v = r[h]
                if messy:
                    if h == "Revenue":
                        v = f"${v:,.2f}"
                    if h == "Discount":
                        v = f"{v * 100:.0f}%"
                    if h == "Region" and i % 17 == 0:
                        v = f"  {v.lower()} "
                    if h == "Order Date":
                        v = v.strftime("%m/%d/%Y")
                    if h == "Units" and i % 53 == 0:
                        v = "N/A"
                    if h == "Cost" and i % 41 == 0:
                        v = ""
                vals.append(v.isoformat() if isinstance(v, dt.date) else v)
            w.writerow(vals)
            if messy and i % 97 == 0:
                w.writerow(vals)  # duplicate rows


def write_xls(path: str, n: int) -> None:
    import xlwt

    wb = xlwt.Workbook()
    ws = wb.add_sheet("Employees")
    rnd = random.Random(5)
    headers = ["Employee ID", "Department", "Gender", "Hire Date", "Salary", "Performance Score", "Location"]
    for c, h in enumerate(headers):
        ws.write(0, c, h)
    date_style = xlwt.easyxf(num_format_str="YYYY-MM-DD")
    for r in range(1, n + 1):
        ws.write(r, 0, 1000 + r)
        ws.write(r, 1, rnd.choice(["Engineering", "Sales", "HR", "Finance", "Operations"]))
        ws.write(r, 2, rnd.choice(["F", "M"]))
        ws.write(r, 3, dt.datetime(2015, 1, 1) + dt.timedelta(days=rnd.randint(0, 3000)), date_style)
        ws.write(r, 4, rnd.randint(45000, 180000))
        ws.write(r, 5, round(rnd.uniform(1, 5), 1))
        ws.write(r, 6, rnd.choice(["New York", "Austin", "Seattle", "Chicago"]))
    wb.save(path)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--rows", type=int, default=2000)
    ap.add_argument("--large", type=int, default=0, help="also write a large CSV with N rows")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    write_sales_xlsx(os.path.join(a.out, "Q3_Sales_Report.xlsx"), a.rows)
    write_csv(os.path.join(a.out, "sales_clean.csv"), a.rows)
    write_csv(os.path.join(a.out, "sales_messy.csv"), a.rows, messy=True)
    write_xls(os.path.join(a.out, "employees.xls"), 300)
    if a.large:
        write_csv(os.path.join(a.out, f"sales_{a.large}.csv"), a.large)
    print("written to", a.out)


if __name__ == "__main__":
    main()
