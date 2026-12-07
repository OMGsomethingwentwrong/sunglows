// cloudfunctions/submitReport/index.js
//
// 观霞打卡。写操作一律走这里：reports 集合对前端不可写，
// 前端只能通过本函数提交，因此 level / city / cycle 都无法被伪造。
//
// 11-16 改：同一人同一帧只保留一条（改判视为更新），并加 60 秒冷却。
// 原来每次点击都 add 一条，用户来回点几下就产生好几条互相矛盾的记录。
const cloud = require('wx-server-sdk');
const { nearestCity } = require('./cities');

cloud.init({ env: cloud.DYNAMIC_CURRENT_ENV });
const db = cloud.database();
const _ = db.command;

/** 允许的帧 key，与前端 constants.js 的 FRAMES 保持一致 */
const VALID_FRAMES = ['t_dawn', 't_dusk', 'm_dawn', 'm_dusk', 'd2_dawn', 'd2_dusk'];

/** 单人单日「新增」上限，防刷 */
const MAX_PER_DAY = 8;

/** 改判冷却（毫秒）：1 分钟内不允许再次修改同一条 */
const COOLDOWN_MS = 60 * 1000;

/** 城市名长度上限 */
const CITY_MAX_LEN = 20;

function bad(error) {
  return { ok: false, error };
}

exports.main = async (event) => {
  const { OPENID } = cloud.getWXContext();
  if (!OPENID) return bad('no_openid');

  const { frameKey, frameDate, level, city, citySource, lng, lat, cycle } = event || {};

  // ---------- 服务端校验：不信任任何前端传值 ----------
  if (!VALID_FRAMES.includes(frameKey)) return bad('bad_frame');
  if (!Number.isInteger(level) || level < 0 || level > 3) return bad('bad_level');
  if (typeof frameDate !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(frameDate)) {
    return bad('bad_date');
  }

  // ★ 必须有可归属的城市（2026-12-06 收紧）。
  // 触发原因：12-05 一位新用户拒绝定位授权，打卡记录 city 与 lng 全空——
  // 这类数据无法归属到任何地点，对校准参考图零价值。
  // 手动搜索城市不需要任何授权，门槛很低，所以直接拒收；
  // 前端已做前置拦截，这里兜住旧版本客户端（0.1.3 及更早）。
  if (typeof city !== 'string' || !city.trim()) {
    return bad('need_city');
  }

  // 只允许报今天及以前（未来日期没有意义，也防刷）
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  if (new Date(frameDate + 'T00:00:00+08:00').getTime() > today.getTime()) {
    return bad('future_date');
  }

  // 经纬度只接受数字，超出中国范围的一律丢弃（不报错，只是不存）
  const lngNum = typeof lng === 'number' && lng >= 73 && lng <= 136 ? lng : null;
  const latNum = typeof lat === 'number' && lat >= 3 && lat <= 54 ? lat : null;

  let cityStr = typeof city === 'string' ? city.trim().slice(0, CITY_MAX_LEN) : '';
  let source = ['gps', 'manual', 'gps-derived', 'none'].includes(citySource) ? citySource : 'none';

  // 前端没给城市名就服务端反查：前端传的字符串不可信，坐标才是原始事实
  if (!cityStr && lngNum !== null && latNum !== null) {
    cityStr = nearestCity(lngNum, latNum);
    if (cityStr) source = 'gps-derived';
  }
  const cycleStr = typeof cycle === 'string' ? cycle.slice(0, 12) : '';

  const col = db.collection('reports');

  // ---------- 同一人同一帧：已有记录就更新，不新增 ----------
  const exist = await col
    .where({ openid: OPENID, frameKey, frameDate })
    .limit(1)
    .get();

  if (exist.data && exist.data.length) {
    const doc = exist.data[0];

    // 判断没变 → 直接当成功，不写库（用户手抖连点不该产生写）
    if (doc.level === level) {
      return { ok: true, isUpdate: false, id: doc._id, same: true };
    }

    // 冷却：防「短时间内反复改」刷数据，也防用户手滑
    const last = doc.updatedAt || doc.createdAt;
    const lastMs = last ? new Date(last).getTime() : 0;
    if (lastMs && Date.now() - lastMs < COOLDOWN_MS) {
      return { ok: false, error: 'cooldown', waitSec: Math.ceil((COOLDOWN_MS - (Date.now() - lastMs)) / 1000) };
    }

    await col.doc(doc._id).update({
      data: {
        level,
        city: cityStr,
        citySource: source,
        lng: lngNum,
        lat: latNum,
        cycle: cycleStr,
        system: String(event.system || '').slice(0, 40),
        revisions: _.inc(1),         // 改判次数，事后能看出"这条判断稳不稳"
        updatedAt: db.serverDate(),
      },
    });
    return { ok: true, isUpdate: true, id: doc._id };
  }

  // ---------- 新增：先过日限 ----------
  const dayStart = new Date();
  dayStart.setHours(0, 0, 0, 0);
  const cnt = await col.where({ openid: OPENID, createdAt: _.gte(dayStart) }).count();
  if (cnt.total >= MAX_PER_DAY) return bad('rate_limited');

  const res = await col.add({
    data: {
      openid: OPENID,
      frameKey,
      frameDate,
      level,
      city: cityStr,
      citySource: source,
      lng: lngNum,
      lat: latNum,
      cycle: cycleStr,
      system: String(event.system || '').slice(0, 40),
      revisions: 0,
      createdAt: db.serverDate(),
      updatedAt: db.serverDate(),
    },
  });

  return { ok: true, isUpdate: false, id: res._id };
};
