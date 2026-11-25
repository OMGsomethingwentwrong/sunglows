"""solar.py — 格点级真太阳几何（NOAA 近似，无外部依赖）。

所有输入输出均为 UTC；时区只是展示层概念（决策文档 §4.3）。
精度：日出日落时刻 ±2 分钟量级，高度角 ±0.01° 量级，对火烧云窗口足够。
"""
import math
from datetime import datetime, timedelta, timezone

ZENITH = 90.833  # 日出日落官方定义：太阳中心在地平线下 0.833°（含大气折射与视半径）


def sun_elevation(lat: float, lon: float, dt_utc: datetime) -> float:
    """太阳高度角（度）。dt_utc 必须带 tzinfo=utc。"""
    n = dt_utc.timetuple().tm_yday - 1 + (dt_utc.hour - 12) / 24 + dt_utc.minute / 1440
    g = math.radians(360.0 / 365.0) * n
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g)
            - 0.006758 * math.cos(2 * g) + 0.000907 * math.sin(2 * g)
            - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                       - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    tst = (dt_utc.hour * 60 + dt_utc.minute + dt_utc.second / 60 + eqtime + 4 * lon) % 1440
    ha = math.radians(tst / 4 - 180)
    lat_r = math.radians(lat)
    sin_e = math.sin(lat_r) * math.sin(decl) + math.cos(lat_r) * math.cos(decl) * math.cos(ha)
    return math.degrees(math.asin(max(-1.0, min(1.0, sin_e))))


def sun_event_time(lat: float, lon: float, date_utc, event: str) -> datetime | None:
    """某日（UTC 日期）日出/日落时刻。event ∈ {"sunrise","sunset"}。极昼极夜返回 None。"""
    is_rise = event == "sunrise"
    n = date_utc.timetuple().tm_yday
    lng_hour = lon / 15.0
    t = n + ((6 if is_rise else 18) - lng_hour) / 24
    m = 0.9856 * t - 3.289
    l = (m + 1.916 * math.sin(math.radians(m)) + 0.020 * math.sin(math.radians(2 * m)) + 282.634) % 360
    ra = math.degrees(math.atan(0.91764 * math.tan(math.radians(l)))) % 360
    ra += math.floor(l / 90) * 90 - math.floor(ra / 90) * 90
    ra /= 15
    sin_dec = 0.39782 * math.sin(math.radians(l))
    cos_dec = math.cos(math.asin(sin_dec))
    cos_h = (math.cos(math.radians(ZENITH)) - sin_dec * math.sin(math.radians(lat))) / (
        cos_dec * math.cos(math.radians(lat)))
    if abs(cos_h) > 1:
        return None  # 极昼/极夜
    h = math.degrees(math.acos(cos_h))
    if is_rise:
        h = 360 - h
    h /= 15
    tt = h + ra - 0.06571 * t - 6.622
    ut = (tt - lng_hour) % 24
    hours = int(ut)
    minutes = int((ut - hours) * 60)
    seconds = int(round((((ut - hours) * 60) - minutes) * 60))
    return datetime(date_utc.year, date_utc.month, date_utc.day, tzinfo=timezone.utc) + timedelta(
        hours=hours, minutes=minutes, seconds=seconds)
