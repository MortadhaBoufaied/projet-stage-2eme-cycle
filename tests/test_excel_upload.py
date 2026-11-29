import io
from pathlib import Path

import pandas as pd

from src.services.tabular_io import read_tabular_bytes


def test_excel_workbook_is_read_like_csv():
    path = Path(__file__).parents[1] / 'data' / 'training' / 'payment_risk_train.csv'
    frame = pd.read_csv(path, nrows=500)
    buffer = io.BytesIO()
    frame.to_excel(buffer, index=False)
    df = read_tabular_bytes(buffer.getvalue(), 'invoices.xlsx')
    assert len(df) == 500
    assert set(frame.columns) <= set(df.columns)
    assert int(df['is_late'].sum()) == int(frame['is_late'].sum())


def test_compact_due_dates_are_not_read_as_timestamps():
    frame = pd.DataFrame({"due_in_date": [20190220.0, 20190301.0], "clear_date": ["2019-02-19", "2019-03-05"]})
    out = read_tabular_bytes(frame.to_csv(index=False).encode(), "x.csv")
    assert out["is_late"].tolist() == [0, 1] and out["delay_days"].tolist() == [0, 4]
