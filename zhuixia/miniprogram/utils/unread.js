// unread.js — 「有没有新回复」的唯一计算入口
//
// 为什么抽出来：
// 这件事被三处需要——小程序启动（决定 tabBar 要不要挂角标）、
// 「我的」页（行内红点 + 打卡数）、消息页（列表）。
// 三处各查一次会把 myFeedback 打三遍，且状态互相打架。
// 统一在这里查一次、结果写进 globalData.msg，全局共享。
//
// 未读判定不写库：用本地「上次查看时间」(msg_seen_at) 和回复时间比。
// 省一次写操作，也避免没有回复时白跑一次写。
const auth = require('./auth');
const { callMyFeedback } = require('./cloud');

/** 与 messages 页共用的已读时间戳键，两处必须一致 */
const SEEN_KEY = 'msg_seen_at';

/** 多久内不重复请求云函数（切前后台、tab 来回切都会触发 onShow） */
const TTL = 60 * 1000;

/** 未读数变化时的订阅者（首页提示条要跟着变） */
const subs = [];

function state() {
  const app = getApp();
  if (!app.globalData.msg) {
    app.globalData.msg = { unread: 0, at: 0, payload: null };
  }
  return app.globalData.msg;
}

function getSeen() {
  return Number(wx.getStorageSync(SEEN_KEY) || 0);
}

/** 只算「有回复且回复时间晚于上次查看」的条数 */
function countUnread(feedbacks) {
  const seen = getSeen();
  return (feedbacks || []).filter(
    (f) => f && f.reply && f.replyAt && +new Date(f.replyAt) > seen
  ).length;
}

/**
 * 订阅未读数变化，返回取消订阅函数。
 * 同一函数重复订阅只算一次（tab 页 onShow 会反复调）。
 */
function onChange(fn) {
  if (typeof fn !== 'function') return () => {};
  if (subs.indexOf(fn) < 0) subs.push(fn);
  return () => {
    const i = subs.indexOf(fn);
    if (i > -1) subs.splice(i, 1);
  };
}

function emit(n) {
  subs.slice().forEach((fn) => {
    try {
      fn(n);
    } catch (e) {
      /* 单个订阅者出错不影响其它 */
    }
  });
}

/**
 * 把未读数同时推给 tabBar 实例和订阅者。
 * 自定义 tabBar 是每个 tab 页一份实例，wx.setTabBarBadge 对它完全无效
 * ——这也是之前「角标一直不出现」的根因。
 */
function pushBadge(n) {
  emit(n);
  let pages = [];
  try {
    pages = getCurrentPages() || [];
  } catch (e) {
    pages = [];
  }
  pages.forEach((p) => {
    if (typeof p.getTabBar !== 'function') return;
    const bar = p.getTabBar();
    if (bar && typeof bar.sync === 'function') bar.sync();
    else if (bar && bar.setData) bar.setData({ badge: n || 0 });
  });
}

/**
 * 拉一次未读状态。
 * @param {{force?: boolean}} opts force=true 时跳过 TTL（用户主动下拉刷新用）
 * @returns {Promise<{unread:number, at:number, payload:any}>}
 */
async function refresh(opts) {
  const force = !!(opts && opts.force);
  const st = state();

  // 没登录就没有「我的消息」可看，连请求都不发
  if (!auth.isLoggedIn()) {
    if (st.unread !== 0) {
      st.unread = 0;
      pushBadge(0);
    }
    st.payload = null;
    return st;
  }

  if (!force && st.at && Date.now() - st.at < TTL) return st;

  try {
    const res = await callMyFeedback();
    if (res && res.ok) {
      st.payload = res;
      st.unread = countUnread(res.feedbacks);
      st.at = Date.now();
      pushBadge(st.unread);
    }
  } catch (e) {
    // 云函数未就绪 / 断网时静默，不影响主流程
    console.warn('[unread] 检查失败', e);
  }
  return st;
}

/** 消息页读完调用：把「已读时间」推到当前，角标归零 */
function markSeen() {
  try {
    wx.setStorageSync(SEEN_KEY, Date.now());
  } catch (e) {
    /* ignore */
  }
  const st = state();
  st.unread = 0;
  pushBadge(0);
}

module.exports = { refresh, markSeen, countUnread, getSeen, onChange, state, SEEN_KEY };
