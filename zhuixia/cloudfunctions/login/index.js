// cloudfunctions/login/index.js
//
// 作用：把当前微信用户的 openid 交给前端。
// 云函数内部通过 getWXContext 直接拿到 OPENID，**不需要前端传 code**，
// 也不需要 AppSecret —— 这比走 code2session 少一整圈。
const cloud = require('wx-server-sdk');

cloud.init({ env: cloud.DYNAMIC_CURRENT_ENV });

const db = cloud.database();

exports.main = async () => {
  const { OPENID, APPID, UNIONID } = cloud.getWXContext();

  // 顺带把头像昵称带回去：换设备或清了本地缓存后，登录一次就能恢复显示，
  // 不用再单独发一次请求。集合/文档不存在时静默跳过。
  let profile = null;
  if (OPENID) {
    try {
      const r = await db.collection('users').doc(OPENID).get();
      if (r && r.data) {
        profile = {
          avatarFileID: r.data.avatarFileID || '',
          nickName: r.data.nickName || '',
        };
      }
    } catch (e) {
      /* 首次使用没有记录，正常 */
    }
  }

  return {
    ok: !!OPENID,
    openid: OPENID || '',
    appid: APPID || '',
    unionid: UNIONID || '',
    profile,
  };
};
