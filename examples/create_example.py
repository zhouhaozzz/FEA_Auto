from pathlib import Path
from openpyxl import Workbook

book = Workbook()
for i, row in enumerate(
    [
        ["Wavelength nm", 10, 20, 30],
        ["Sigma X mm", 28, 40, 60],
        ["Sigma Y mm", 2, 4, 5],
        ["Reserved", 0, 0, 0],
        ["Absorbed W", 1, 2, 3],
    ]
):
    book.active.append(["M1 DEMO_1k" if i == 0 else None, *row])
book.save(Path(__file__).with_name("beams.xlsx"))
