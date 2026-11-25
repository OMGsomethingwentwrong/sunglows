// privacy.js — 隐私授权保险
//
// 背景：使用 wx.getLocation / wx.saveImageToPhotosAlbum 这类隐私接口前，
// 用户必须已同意《用户隐私保护指引》，否则接口直接失败（不是返回错误码，是 fail）。
// 后台配置好后，微信一般会在首次调用时自动弹官方弹窗；
// 但不同基础库版本、不同进入路径（比如从分享卡片直接进某个页面）行为有差异，
// 真机上出现过「弹窗没弹、接口静默失败」的情况——用户会以为程序坏了。
//
// 这里显式查一次、没授权就主动拉起，把不确定性抹掉。
// 所有 API 都做 typeof 守卫：低版本基础库没有这些方法时直接放行，
// 退回官方自动弹窗的老行为，绝不因为兼容性判断把主流程卡死。

/**
 * 确保用户已同意隐私保护指引。
 * @returns {Promise<boolean>} true=可以调隐私接口；false=用户拒绝或不支持
 */
function ensure() {
  return new Promise((resolve) => {
    // 基础库过老：没有这套 API，交给微信原生行为
    if (typeof wx.getPrivacySetting !== 'function') return resolve(true);

    wx.getPrivacySetting({
      success: (r) => {
        // 已同意过，或本小程序未声明隐私接口
        if (!r || !r.needAuthorization) return resolve(true);
        if (typeof wx.requirePrivacyAuthorize !== 'function') return resolve(true);
        wx.requirePrivacyAuthorize({
          success: () => resolve(true),
          fail: () => resolve(false),
        });
      },
      fail: () => resolve(true),
    });
  });
}

module.exports = { ensure };
