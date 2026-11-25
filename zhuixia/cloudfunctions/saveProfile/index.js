// cloudfunctions/saveProfile/index.js
//
// 保存用户头像与昵称。
//
// 为什么需要云函数：users 集合对前端是只读的（防止用户改别人的资料），
// 写操作统一走服务端，openid 由 getWXContext 提供，前端传不了也改不了。
//
// 头像文件由前端用 wx.cloud.uploadFile 直传云存储，这里只存 fileID。
const cloud = require('wx-server-sdk');

cloud.init({ env: cloud.DYNAMIC_CURRENT_ENV });

const db = cloud.database();
const COL = 'users';
const NICK_MAX = 24;
const FILEID_MAX = 300;

exports.main = async (event) => {
  const { OPENID } = cloud.getWXContext();
  if (!OPENID) return { ok: false, error: 'no_openid' };

  const src = event || {};
  const patch = { updatedAt: new Date() };

  // 只接受 cloud:// 开头的云存储 fileID，避免被塞外链
  const fid = typeof src.avatarFileID === 'string' ? src.avatarFileID.trim() : '';
  if (fid) {
    if (!fid.startsWith('cloud://') || fid.length > FILEID_MAX) {
      return { ok: false, error: 'bad_fileid' };
    }
    patch.avatarFileID = fid;
  }

  const nick = typeof src.nickName === 'string' ? src.nickName.trim() : '';
  if (nick) patch.nickName = nick.slice(0, NICK_MAX);

  if (Object.keys(patch).length === 1) {
    return { ok: false, error: 'nothing_to_save' };
  }

  const doc = db.collection(COL).doc(OPENID);

  try {
    await doc.update({ data: patch });
  } catch (e) {
    // 集合不存在（首次使用）或文档不存在 → 改用 set（不存在则建）
    try {
      await db.createCollection(COL);
    } catch (e2) {
      /* 已存在会报 -501001，忽略 */
    }
    try {
      await doc.set({ data: { ...patch, createdAt: new Date() } });
    } catch (e3) {
      return { ok: false, error: 'write_failed', detail: String(e3 && e3.errMsg || e3) };
    }
  }

  return { ok: true, avatarFileID: patch.avatarFileID || '', nickName: patch.nickName || '' };
};
