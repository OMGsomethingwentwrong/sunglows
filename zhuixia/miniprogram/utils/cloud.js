// cloud.js — 数据读取与用户态
const { USE_MOCK, MOCK_MANIFEST } = require('./constants');

/**
 * 读取最新一期清单。
 * 云端存在云数据库 meta 集合的 latest 文档（不用文件，避免临时链接和域名问题）。
 * 本地演示时返回 MOCK_MANIFEST。
 */
async function getManifest() {
  if (USE_MOCK) {
    // 模拟一点网络延迟，让骨架屏有机会出现，便于调样式
    await new Promise((r) => setTimeout(r, 160));
    return MOCK_MANIFEST;
  }
  const db = wx.cloud.database();
  const res = await db.collection('meta').doc('latest').get();
  return res.data;
}

/**
 * 取 openid（静默，不弹授权框）。已缓存则直接返回。
 */
function getOpenid() {
  const app = getApp();
  if (app.globalData.openid) return Promise.resolve(app.globalData.openid);
  if (USE_MOCK) return Promise.resolve('mock-openid');

  return wx.cloud
    .callFunction({ name: 'login' })
    .then((res) => {
      const openid = (res.result && res.result.openid) || '';
      app.globalData.openid = openid;
      return openid;
    })
    .catch(() => '');
}

/**
 * 提交打卡。
 * 写操作一律走云函数：集合安全规则设为不可写，前端伪造不了 level/city。
 */
async function submitReport(payload) {
  if (USE_MOCK) {
    console.log('[mock] submitReport', payload);
    return { ok: true, mock: true };
  }
  const res = await wx.cloud.callFunction({ name: 'submitReport', data: payload });
  return res.result || { ok: false };
}

/**
 * 提交意见反馈。
 */
async function submitFeedback(payload) {
  if (USE_MOCK) {
    console.log('[mock] submitFeedback', payload);
    return { ok: true, mock: true };
  }
  const res = await wx.cloud.callFunction({ name: 'submitFeedback', data: payload });
  return res.result || { ok: false };
}


/**
 * 我的消息：反馈与打卡记录（含官方回复）。
 * 集合对前端不可读，只能经云函数用自己的 openid 查。
 */
async function callMyFeedback() {
  if (USE_MOCK) {
    return {
      ok: true,
      feedbacks: [
        { _id: 'm1', content: '（演示）希望增加川西的点位', createdAt: Date.now() - 7200000,
          reply: '（演示）已记下，川西点位在排期里。', replyAt: Date.now() - 3600000 },
      ],
      reports: [
        { _id: 'm2', frameKey: 't_dusk', frameDate: '2026-11-16', level: 2, createdAt: Date.now() - 5400000 },
      ],
    };
  }
  const res = await wx.cloud.callFunction({ name: 'myFeedback' });
  return (res && res.result) || { ok: false };
}


/**
 * 城市级数值（首页城市搜索用）。
 *
 * 走 wx.cloud.downloadFile 而不是 wx.request：tcb.qcloud.la 不在 request 合法域名里，
 * 真机上 wx.request 会直接失败（开发工具勾了「不校验域名」所以看不出来）。
 * 下载后用 FileSystemManager 读文本再 JSON.parse——downloadFile 给的是临时文件路径。
 */
async function getCityValues(fileID) {
  if (!fileID) return null;
  try {
    const { tempFilePath } = await wx.cloud.downloadFile({ fileID });
    const txt = wx.getFileSystemManager().readFileSync(tempFilePath, 'utf8');
    const data = JSON.parse(txt);
    return data && data.cities ? data : null;
  } catch (e) {
    console.warn('[city] 城市数值读取失败', e);
    return null;
  }
}


/**
 * 保存头像 / 昵称。
 * users 集合对前端只读，写操作必须走云函数——否则任何人都能改别人的资料。
 */
async function saveProfile(patch) {
  if (USE_MOCK) return { ok: true, ...(patch || {}) };
  try {
    const r = await wx.cloud.callFunction({ name: 'saveProfile', data: patch || {} });
    return (r && r.result) || { ok: false };
  } catch (e) {
    console.warn('[profile] 保存失败', e);
    return { ok: false, error: 'call_failed' };
  }
}

module.exports = {
  saveProfile,
  getManifest,
  getCityValues,
  callMyFeedback,
  getOpenid,
  submitReport,
  submitFeedback,
};
