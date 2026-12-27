from tenno_ledger.timeutil import is_utc_timestamp, utc_now


def test_utc_now_has_rfc3339_shape() -> None:
    now = utc_now()
    assert now.endswith("Z")
    assert is_utc_timestamp(now)


def test_is_utc_timestamp_accepts_valid_values() -> None:
    assert is_utc_timestamp("2026-08-26T00:00:00Z")
    assert is_utc_timestamp("2026-08-26T00:00:00.123456Z")


def test_is_utc_timestamp_rejects_invalid_values() -> None:
    for value in (
        "",
        "not-a-date",
        "2026-08-26T00:00:00",
        "2026-08-26 00:00:00Z",
        "2026-08-26T00:00:00+02:00",
        "2026-08-26T00:00:00z",
        "2026-8-6T0:00:00Z",
        "٢٠٢٦-08-26T00:00:00Z",
        "2026-02-30T00:00:00Z",
        "2026-08-26T00:00:00Z\n",
    ):
        assert not is_utc_timestamp(value), value
