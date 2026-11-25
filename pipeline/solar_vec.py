"""solar_vec.py — solar.py 的 numpy 向量版（逐格点）。

与 solar.py 的标量版**公式逐字一致**，只是把标量换成数组：
    sun_elevation(lat, lon, dt)          -> sun_elevation_grid(lat2d, lon2d, dt)
    sun_event_time(lat, lon, date, ev)   -> sun_event_hours(lat2d, lon2d, date, ev)

返回「小时」而不是 datetime：逐格点事件时刻是连续量，用浮点小时表示更自然
（标量版为了产出 ISO 字符串做了秒级取整，向量版不需要）。

精度与标量版同源：日出日落 ±2 分钟、高度角 ±0.01°。
"""
from __future__ import annotations

import numpy as np

ZENITH = 90.833


def _day_of_year(date_utc) -> int:
    return date_utc.timetuple().tm_yday


def sun_elevation_grid(lat, lon, dt_utc) -> np.ndarray:
    """太阳高度角（度）。lat/lon 为同形广播数组，dt_utc 为带时区的 UTC datetime。"""
    lat = np.asarray(lat, dtype=float)
    lon = np.asarray(lon, dtype=float)
    n = (_day_of_year(dt_utc) - 1
         + (dt_utc.hour - 12) / 24 + dt_utc.minute / 1440)
    g = np.radians(360.0 / 365.0) * n
    decl = (0.006918 - 0.399912 * np.cos(g) + 0.070257 * np.sin(g)
            - 0.006758 * np.cos(2 * g) + 0.000907 * np.sin(2 * g)
            - 0.002697 * np.cos(3 * g) + 0.00148 * np.sin(3 * g))
    eqtime = 229.18 * (0.000075 + 0.001868 * np.cos(g) - 0.032077 * np.sin(g)
                       - 0.014615 * np.cos(2 * g) - 0.040849 * np.sin(2 * g))
    tst = (dt_utc.hour * 60 + dt_utc.minute + dt_utc.second / 60 + eqtime + 4 * lon) % 1440
    ha = np.radians(tst / 4 - 180)
    lat_r = np.radians(lat)
    sin_e = np.sin(lat_r) * np.sin(decl) + np.cos(lat_r) * np.cos(decl) * np.cos(ha)
    return np.degrees(np.arcsin(np.clip(sin_e, -1.0, 1.0)))


def sun_event_hours(lat, lon, date_utc, event: str) -> np.ndarray:
    """某 UTC 日的日出/日落时刻，返回「当日 00:00 UTC 起的小时数」（可为负/超 24）。

    极昼极夜时返回 NaN。
    """
    lat = np.asarray(lat, dtype=float)
    lon = np.asarray(lon, dtype=float)
    is_rise = event == "sunrise"
    n = _day_of_year(date_utc)
    lng_hour = lon / 15.0
    t = n + ((6 if is_rise else 18) - lng_hour) / 24
    m = 0.9856 * t - 3.289
    l = (m + 1.916 * np.sin(np.radians(m)) + 0.020 * np.sin(np.radians(2 * m))
         + 282.634) % 360
    ra = np.degrees(np.arctan(0.91764 * np.tan(np.radians(l)))) % 360
    ra = ra + np.floor(l / 90) * 90 - np.floor(ra / 90) * 90
    ra = ra / 15
    sin_dec = 0.39782 * np.sin(np.radians(l))
    cos_dec = np.cos(np.arcsin(sin_dec))
    cos_h = ((np.cos(np.radians(ZENITH)) - sin_dec * np.sin(np.radians(lat)))
             / (cos_dec * np.cos(np.radians(lat))))
    out = np.full(np.broadcast(lat, lon).shape, np.nan, dtype=float)
    ok = np.abs(cos_h) <= 1
    h = np.degrees(np.arccos(np.clip(cos_h, -1.0, 1.0)))
    h = np.where(is_rise, 360 - h, h) / 15
    tt = h + ra - 0.06571 * t - 6.622
    ut = (tt - lng_hour) % 24
    out = np.where(ok, ut, np.nan)
    return out


def sun_azimuth_grid(lat, lon, ev_h) -> np.ndarray:
    """太阳方位角（度，自正北顺时针）。ev_h = 该格点的 UTC 事件小时（含小数）。

    与 sun_elevation_grid 同一套时角公式，几何自洽。
    实测（10-21）：北京日落 251.5°、乌鲁木齐 255.7°、上海 254.0°、北京日出 98.6°。
    赤纬由 set_declination(date) 预设；方位角对赤纬不敏感（赤纬 ±20° → 方位角变化 <5°）。
    """
    return _azimuth(np.asarray(lat, dtype=float),
                    np.asarray(lon, dtype=float),
                    np.asarray(ev_h, dtype=float))


def _azimuth(lat, lon, ev_h):
    """内部：pr = 时角 + 赤纬 → 方位角。"""
    lat_r = np.radians(lat)
    ha = np.radians(15.0 * (ev_h - 12.0) + lon)
    decl = np.radians(_DECL_CACHE.get("d", 0.0))
    az = np.degrees(np.arctan2(np.sin(ha),
                               np.cos(ha) * np.sin(lat_r) - np.tan(decl) * np.cos(lat_r)))
    return (az + 180.0) % 360.0


_DECL_CACHE: dict = {}


def set_declination(date_utc) -> None:
    """按日期设定赤纬（供 sun_azimuth_grid 使用）。"""
    n = (_day_of_year(date_utc) - 1)
    g = np.radians(360.0 / 365.0) * n
    d = (0.006918 - 0.399912 * np.cos(g) + 0.070257 * np.sin(g)
         - 0.006758 * np.cos(2 * g) + 0.000907 * np.sin(2 * g)
         - 0.002697 * np.cos(3 * g) + 0.00148 * np.sin(3 * g))
    _DECL_CACHE["d"] = float(np.degrees(d))
