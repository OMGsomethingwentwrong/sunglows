// cloudfunctions/myFeedback/index.js
//
// 我的消息：返回「我」提交过的意见反馈（含官方回复）和观霞打卡。
// 为什么必须走云函数：feedbacks / reports 两个集合对前端不可读（安全规则 read=false），
// 只有带着管理员权限的云函数能查；函数内强制按 OPENID 过滤，用户只能看到自己的。
const cloud = require('wx-server-sdk');
const { nearestCity } = require('./cities');

cloud.init({ env: cloud.DYNAMIC_CURRENT_ENV });
const db = cloud.database();

const LIMIT = 30;

const FEEDBACK_FIELDS = {
  content: true,
  contact: true,
  page: true,
  frameKey: true,
  createdAt: true,
  reply: true,
  replyAt: true,
};

const REPORT_FIELDS = {
  frameKey: true,
  lng: true,
  lat: true,
  frameDate: true,
  level: true,
  city: true,
  cycle: true,
  createdAt: true,
  updatedAt: true,
  revisions: true,
};

exports.main = async () => {
  const { OPENID } = cloud.getWXContext();
  if (!OPENID) return { ok: false, error: 'no_openid' };

  const [fb, rp] = await Promise.all([
    db
      .collection('feedbacks')
      .where({ openid: OPENID })
      .field(FEEDBACK_FIELDS)
      .orderBy('createdAt', 'desc')
      .limit(LIMIT)
      .get()
      .catch((e) => {
        console.warn('[myFeedback] feedbacks 查询失败', e && e.errCode);
        return { data: [] };
      }),
    db
      .collection('reports')
      .where({ openid: OPENID })
      .field(REPORT_FIELDS)
      .orderBy('createdAt', 'desc')
      .limit(LIMIT)
      .get()
      .catch((e) => {
        console.warn('[myFeedback] reports 查询失败', e && e.errCode);
        return { data: [] };
      }),
  ]);

  // 老记录没存 city（改版前），这里按坐标现算，避免历史数据在页面上空白
  const reports = (rp.data || []).map((r) => ({
    ...r,
    city: r.city || nearestCity(r.lng, r.lat),
  }));

  return {
    ok: true,
    feedbacks: fb.data || [],
    reports,
  };
};
