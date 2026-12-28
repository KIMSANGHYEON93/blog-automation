from datetime import datetime, timedelta
from unittest.mock import Mock, call, patch

import pytest

from scripts import update_dashboard as d

NOW = datetime(2026, 12, 22, 15)
START, END = d.completed_window(NOW)


def post(day, flag="", status="발행완료"):
    row = [""] * 19
    row[9], row[17], row[18] = status, str(day), flag
    return row


def render(rows, weeks, existing=()):
    book = Mock()
    sheet = book.worksheet.return_value
    sheet.row_count = 1000
    sheet.get_all_values.return_value = list(existing)
    with patch.object(d, "format_dashboard"):
        d.update_dashboard_tab(book, d.compute_status_counts(rows), {}, {}, {}, weeks, as_of=NOW)
    return {
        d.gspread.utils.a1_to_rowcol(item["range"]): item["values"][0][0]
        for item in sheet.batch_update.call_args.args[0]
    }


def test_thirteenth_week_and_all_time():
    rows = [post(START + timedelta(weeks=i)) for i in range(-1, 13)]
    rows += [post(END - timedelta(seconds=1), status="발행실패"), post("invalid")]
    weeks = d.compute_weekly_kpi(rows, as_of=NOW)
    assert len(weeks) == 12
    assert weeks[0]["week"] == "2026-W40"
    assert weeks[0]["cumulative"] == 2
    assert weeks[-1]["cumulative"] == 13
    cells = render(rows, weeks)
    assert cells[19, 6] == "15"
    assert cells[15, 1].startswith("2026-W51")
    assert "목표 90%+" in cells[3, 3]
    assert cells[15, 7] == "50%"


def test_year_boundary_and_sheet_serial():
    weeks = d.compute_weekly_kpi(
        [post("46104.63329"), post("2027-01-03 23:59")], as_of=datetime(2027, 1, 4)
    )
    assert weeks[-1]["week"] == "2026-W53"
    assert weeks[-1]["new"] == 1
    assert weeks[-1]["cumulative"] == 2


def test_gsc_legacy_then_zero_partial_and_missing(capsys):
    dates = [END - timedelta(days=i) for i in range(14, 7, -1)]
    data = [
        dict(date=str(day.date()), clicks=n, impressions=500, position=3)
        for day, n in zip(dates, [19] * 6 + [16])
    ]
    for partial in (False, True):
        if partial:
            data.append(dict(date="2026-12-19", clicks=0, impressions=1, position=3))
        metrics = d.aggregate_gsc_by_week(data, START, 12)
        weeks = d.compute_weekly_kpi([], metrics, as_of=NOW)
        assert weeks[-2]["daily_clicks"] == "18.6"
        assert weeks[-1]["clicks"] == (0 if partial else None)
        cells = render([], weeks)
        assert cells[15, 12] == ("0.0" if partial else "미수집")
        assert "18.6" not in cells[20, 2]
        assert "GA4" in cells[20, 1]
        assert ("1/7일 불완전" if partial else "미수집") in cells[20, 2]
        d.print_summary({}, {}, {}, {}, weeks)
        assert "미수집" in capsys.readouterr().out


def test_index_evidence_and_sample(tmp_path):
    weeks = d.compute_weekly_kpi([post(START, flag) for flag in ("O", "X", "", "?")], as_of=NOW)
    assert weeks[0]["indexed"] == "1/2 · 미확인 2"
    assert d.index_sample(tmp_path, NOW) == "표본 미수집"
    (tmp_path / "check_index_20261223_140005.log").write_text("다음 날")
    log = tmp_path / "check_index_20261222_140005.log"
    log.write_text("2026-12-22 14:07:24 [INFO] 최근 60일 발행 글 색인: 40/50건")
    assert d.index_sample(tmp_path, NOW) == "2026-12-22 최근 60일 발행 표본 40/50"
    log.write_text("2026-12-22 14:07:24 최근 60일 발행 글 색인: 0/0건")
    assert d.index_sample(tmp_path, NOW) == "표본 미수집"


def test_manual_cells_never_reassigned():
    weeks = d.compute_weekly_kpi([], as_of=NOW)
    old = [[], [], [], ["", weeks[0]["period"]] + [""] * 11 + ["=1", "발행완료"]]
    assert all(col < 14 for _, col in render([], weeks, old))
    old[3][1] = "03/02~03/08"
    with pytest.raises(ValueError, match="N:O"):
        render([], weeks, old)


def legacy_sheet():
    grid = [[""] * 15 for _ in range(34)]
    grid[12][0], grid[13][0] = "Go/No-Go 게이트", "항목"
    grid[12][1:13] = [
        "05/04~05/10",
        "-",
        "-",
        "0",
        "156",
        "-",
        "0",
        "5749",
        "248",
        "4.3%",
        "35.4",
        "9.3",
    ]
    grid[13][1:13] = [
        "05/11~05/17",
        "-",
        "-",
        "0",
        "156",
        "-",
        "0",
        "6116",
        "195",
        "3.2%",
        "27.9",
        "9.6",
    ]
    grid[14][:13] = [
        "목표",
        "05/18~05/24",
        "90%+",
        "-",
        "0",
        "156",
        "95%+",
        "10+",
        "500+",
        "130",
        "2%+",
        "20+",
        "30위 이내",
    ]
    grid[15][:3] = ["W10 CTR 1%+", "≥ 1%", "8.9%"]
    grid[16][:3] = ["총 발행수", "156", "=AVERAGE(L4:L15)"]
    return grid


@pytest.mark.parametrize("verdict", ["8.9%", "=K13"])
@pytest.mark.parametrize("legacy", ["38.0명", "=AVERAGE(L4:L15)", "메모"])
def test_migrate_twice_preserves_gate(verdict, legacy):
    grid = legacy_sheet()
    archive = [row[:13] for row in grid[12:14]]
    grid[15][2] = verdict
    grid[16][2] = legacy
    for run, day in enumerate((NOW, NOW, NOW + timedelta(weeks=1))):
        weeks = d.compute_weekly_kpi([], as_of=day)
        changes = render([], weeks, grid)
        assert any(r in (32, 33, 34) for r, _ in changes) == (run == 0)
        for (row, col), value in changes.items():
            assert row != 16 and col < 14 and (row, col) != (17, 3)
            grid[row - 1][col - 1] = value
        assert grid[31][0] == "이전 Go/No-Go 게이트 보관 (16행 판정 참고)"
        assert [row[:13] for row in grid[32:34]] == archive
        assert [row[1] for row in grid[3:15]] == [wk["period"] for wk in weeks]
        assert grid[16][:3] == ["이전 기록 (현재 집계 제외)", "156", legacy]
        assert grid[18][4].startswith("전체 발행")
        assert grid[18][5] == "0"
        assert grid[15][:3] == ["W10 CTR 1%+", "≥ 1%", verdict]
        assert grid[14][0].startswith(weeks[-1]["week"])
        assert grid[14][1] == weeks[-1]["period"]
        assert "목표" not in "".join(grid[14])
        assert grid[2][10].count("목표 2%+") == 1


@pytest.mark.parametrize(
    ("row", "col", "value"),
    [
        (12, 0, "사용자 제목"),
        (13, 0, "=A13"),
        (12, 8, "=I4"),
        (31, 0, "메모"),
        (31, 12, 0),
        (33, 12, "=A1"),
        (32, 12, '=IF(TRUE,"","")'),
        (14, 2, "=C16"),
        (14, 13, 0),
        (14, 14, '=IF(TRUE,"","")'),
        (16, 0, "=A1"),
        (18, 4, "메모"),
        (18, 5, "=F15"),
    ],
)
def test_conflict_before_any_write(monkeypatch, row, col, value):
    grid = legacy_sheet()
    grid[row][col] = value
    book = Mock()
    sheet = book.worksheet.return_value
    sheet.row_count = 1000
    sheet.get_all_values.return_value = grid
    book.sheet1.get_all_values.return_value = [["header"]]
    monkeypatch.setattr(d, "connect", lambda *_: book)
    monkeypatch.setattr(d.sys, "argv", ["dashboard", "--creds", __file__])
    monkeypatch.delenv("TISTORY_BLOG", raising=False)
    with patch.object(d, "fill_keyword_meta") as meta, pytest.raises(ValueError):
        d.main()
    meta.assert_not_called()
    assert sheet.method_calls == [call.get_all_values(value_render_option="FORMULA")]


def test_position_weight_excludes_unobserved_days():
    data = [
        dict(date="2026-12-14", clicks=0, impressions=1, position=100),
        dict(date="2026-12-15", clicks=0, impressions=99, position=1),
        dict(date="2026-12-16", clicks=0, impressions=0, position=500),
        dict(date="2026-12-17", clicks=0, impressions=42),
        dict(date="2026-12-18", clicks=0, impressions=8, position=None),
    ]
    metrics = d.aggregate_gsc_by_week(data, START, 12)
    assert metrics[12]["position_impressions"] == 100
    assert metrics[12]["avg_position"] == pytest.approx(1.99)
    assert metrics[12]["impressions"] == 150
    for entries, expected in ((data, "1.99"), (data[2:], "미수집"), ([], "미수집")):
        weeks = d.compute_weekly_kpi([], d.aggregate_gsc_by_week(entries, START, 12), as_of=NOW)
        assert render([], weeks)[15, 13] == expected


@pytest.mark.parametrize("problem", ["title", "manual", "capacity"])
def test_preflight_reports_exact_conflicts_without_writes(problem):
    grid = legacy_sheet()
    book = Mock()
    sheet = book.worksheet.return_value
    sheet.get_all_values.return_value = grid
    sheet.row_count = 34
    if problem == "title":
        grid[13][0] = ""
        expected = "A14"
    elif problem == "manual":
        grid[3][13], grid[9][14], grid[14][13] = 0, '=IF(TRUE,"","")', "수동"
        expected = "4행, 10행, 15행.*5개 탭"
    else:
        sheet.row_count = 33
        expected = "34행"
    weeks = d.compute_weekly_kpi([], as_of=NOW)
    with pytest.raises(ValueError, match=expected):
        d.update_dashboard_tab(book, d.compute_status_counts([]), {}, {}, {}, weeks)
    assert sheet.method_calls == [call.get_all_values(value_render_option="FORMULA")]


def test_잠금으로_건너뛴_날에는_마지막_유효_표본의_측정일을_표시한다(tmp_path):
    def log(day, text):
        (tmp_path / f"check_index_202612{day}_140003.log").write_text(text, encoding="utf-8")

    log(18, "2026-12-18 14:03:00 최근 60일 발행 글 색인: 39/50건")
    log(19, "2026-12-19 14:07:23 최근 60일 발행 글 색인: 44/50건")
    log(20, "2026-12-20 14:05:00 최근 60일 발행 글 색인: 0/0건")
    log(21, "2026-12-21 14:05:00 최근 60일 발행 글 색인: 51/50건")
    log(22, "[SKIP] 다른 파이프라인 실행 중 — check_index 스킵")
    log(23, "2026-12-23 14:05:00 최근 60일 발행 글 색인: 50/50건")
    assert d.index_sample(tmp_path, NOW) == "2026-12-19 최근 60일 발행 표본 44/50"


def test_같은_로그의_미래_기록과_빈_표본을_건너뛰고_0건_색인을_인정한다(tmp_path):
    (tmp_path / "check_index_20261222_140003.log").write_text(
        "2026-12-22 14:01:00 최근 60일 발행 글 색인: 0/50건\n"
        "2026-12-22 14:02:00 최근 60일 발행 글 색인: 0/0건\n"
        "2026-12-22 16:00:00 최근 60일 발행 글 색인: 10/50건\n",
        encoding="utf-8",
    )
    assert d.index_sample(tmp_path, NOW) == "2026-12-22 최근 60일 발행 표본 0/50"


def test_검증통과율은_저장된_최종_판정만_집계한다():
    rows = []
    for raw in ('{"passed": true}', '{"passed": false, "is_accurate": true, "is_logical": true}',
                '{"passed": "true"}', '{"passed": 1}', '{"unknown": true}', "", "invalid"):
        row = post(START) + ["", "", "", raw]
        rows.append(row)
    weeks = d.compute_weekly_kpi(rows, as_of=NOW)
    assert weeks[0]["verified_rate"] == "50%"
    assert weeks[1]["verified_rate"] == "-"


@pytest.mark.parametrize(("inner", "expected"), [
    ({"is_accurate": True, "is_logical": True}, True),
    ({"is_accurate": True, "is_logical": False}, False),
    ({"is_accurate": "false", "is_logical": True}, None),
    ({"unknown": True}, None),
])
def test_이전_검증_형식도_명시적_참거짓만_인정한다(inner, expected):
    import json

    raw = json.dumps({"content": [{"text": json.dumps(inner)}]})
    assert d.is_verified_pass(raw) is expected
