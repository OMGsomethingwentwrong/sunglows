// cloudfunctions/submitFeedback/index.js
//
// 意见反馈。要点：
//   1) 必须做内容安全检测（msgSecCheck）—— 用户可发布内容的页面，
//      不做检测是审核常见驳回项（"用户可发布违规信息"）。
//   2) 联系方式是自由文本，不校验格式（微信号规则复杂，正则一定误杀）。
//   3) 检测接口异常时放行但打标记，避免接口抖动导致所有反馈都发不出去。
const cloud = require('wx-server-sdk');

cloud.init({ env: cloud.DYNAMIC_CURRENT_ENV });
const db = cloud.database();
const _ = db.command;

const CONTENT_MIN = 2;
const CONTENT_MAX = 300;
const CONTACT_MAX = 40;
const MAX_PER_DAY = 10;

function bad(error) {
  return { ok: false, error };
}

exports.main = async (event) => {
  const { OPENID } = cloud.getWXContext();
  if (!OPENID) return bad('no_openid');

  const { content, contact, page, frameKey } = event || {};

  if (typeof content !== 'string') return bad('bad_content');
  const text = content.trim();
  if (text.length < CONTENT_MIN) return bad('too_short');
  if (text.length > CONTENT_MAX) return bad('too_long');

  // ---------- 频率限制 ----------
  const dayStart = new Date();
  dayStart.setHours(0, 0, 0, 0);
  const cnt = await db
    .collection('feedbacks')
    .where({ openid: OPENID, createdAt: _.gte(dayStart) })
    .count();
  if (cnt.total >= MAX_PER_DAY) return bad('rate_limited');

  // ---------- 内容安全检测 ----------
  // 参数随接口版本有调整，以微信官方「内容安全」文档为准。
  let checked = false;
  let risky = false;
  try {
    const r = await cloud.openapi.security.msgSecCheck({
      content: text,
      version: 2,
      scene: 2,
      openid: OPENID,
    });
    checked = true;
    const suggest = r && r.result && r.result.suggest;
    if (suggest && suggest !== 'pass') risky = true;
  } catch (e) {
    // 接口不可用（权限/额度/网络）不阻塞提交，但要留痕
    console.warn('[submitFeedback] msgSecCheck 未完成', e && e.errCode, e && e.errMsg);
  }

  if (risky) return bad('content_risky');

  // ---------- 落库 ----------
  const res = await db.collection('feedbacks').add({
    data: {
      openid: OPENID,
      content: text,
      // 自由文本，不校验格式
      contact: typeof contact === 'string' ? contact.trim().slice(0, CONTACT_MAX) : '',
      page: typeof page === 'string' ? page.slice(0, 64) : '',
      frameKey: typeof frameKey === 'string' ? frameKey.slice(0, 16) : '',
      secChecked: checked,   // 事后能分辨哪些没过安全检测
      system: (event.system || '').slice(0, 40),
      status: 'new',         // new | read | done
      createdAt: db.serverDate(),
    },
  });

  return { ok: true, id: res._id };
};
