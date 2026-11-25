// auth.js — 登录态
//
// 说明：个人主体小程序**无法**使用 getPhoneNumber（该能力要求企业认证），
// 所以这里没有账号密码，只有云函数返回的 openid。
// 对用户而言，"登录过"体现在本地缓存 + 云端记录，不是可注册的账号体系。
//
// 注意：调用 login 云函数**不需要 wx.login 换 code**——
// 云函数内 getWXContext() 直接就有 OPENID，少一整圈请求。
const { USE_MOCK } = require('./constants');

const KEY = 'zx_user';

function getUser() {
  try {
    return wx.getStorageSync(KEY) || null;
  } catch (e) {
    return null;
  }
}

function isLoggedIn() {
  return !!getUser();
}

function saveUser(u) {
  try {
    wx.setStorageSync(KEY, u);
  } catch (e) {
    /* 存储失败不影响本次会话 */
  }
  return u;
}

function login() {
  if (isLoggedIn()) return Promise.resolve(getUser());

  if (USE_MOCK) {
    return Promise.resolve(saveUser({ openid: 'mock-openid', at: Date.now(), mock: true }));
  }

  return wx.cloud
    .callFunction({ name: 'login' })
    .then((res) => {
      const r = res.result || {};
      if (!r.ok || !r.openid) throw new Error('no_openid');
      const app = getApp();
      if (app) app.globalData.openid = r.openid;
      // login 云函数会带回 users 里已存的头像昵称。不落本地的话，
      // 换设备或退出重登后头像会变回灰图——云端明明有，前端却丢了。
      if (r.profile && (r.profile.avatarFileID || r.profile.nickName)) {
        saveProfileLocal({
          avatarFileID: r.profile.avatarFileID || '',
          nickName: r.profile.nickName || '',
        });
      }
      return saveUser({ openid: r.openid, at: Date.now() });
    });
}

const PROFILE_KEY = 'zx_profile';

/**
 * 头像昵称本地缓存。
 * 云端是权威（users 集合），本地这份只是为了进「我的」页不闪、离线也能显示。
 */
function getProfile() {
  try {
    const v = wx.getStorageSync(PROFILE_KEY);
    return v && typeof v === 'object' ? v : { avatarFileID: '', nickName: '' };
  } catch (e) {
    return { avatarFileID: '', nickName: '' };
  }
}

function saveProfileLocal(p) {
  const merged = Object.assign(getProfile(), p || {});
  try {
    wx.setStorageSync(PROFILE_KEY, merged);
  } catch (e) {
    /* ignore */
  }
  return merged;
}

/** 退出登录：清本地登录态与头像昵称缓存；云端记录保留，重新登录可继续查看 */
function logout() {
  try {
    wx.removeStorageSync(KEY);
    wx.removeStorageSync(PROFILE_KEY);
  } catch (e) {
    /* ignore */
  }
  const app = getApp();
  if (app) app.globalData.openid = '';
}

module.exports = {
  getProfile,
  saveProfileLocal,
  getUser,
  isLoggedIn,
  login,
  logout,
};
