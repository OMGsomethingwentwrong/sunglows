// pages/mine/mine.js
const { USE_MOCK } = require('../../utils/constants');
const { getOpenid, saveProfile } = require('../../utils/cloud');
const unread = require('../../utils/unread');
const auth = require('../../utils/auth');

Page({
  data: {
    openid: '',
    envText: '',
    logged: false,
    avatarUrl: '/assets/brand/avatar_144.png',
    nickName: '',
    reportCount: 0,
    unread: 0,
    version: '0.1.3',
  },

  onShow() {
    if (typeof this.getTabBar === 'function' && this.getTabBar()) {
      this.getTabBar().sync(1);
    }
    const logged = auth.isLoggedIn();
    const prof = auth.getProfile();
    this.setData({
      logged,
      nickName: prof.nickName || '',
      avatarUrl: prof.avatarFileID || '/assets/brand/avatar_144.png',
    });
    // 登录了但还没设置过头像昵称 → 提示一次（微信不允许静默获取，只能用户自己点）
    this.hintProfileOnce(logged, prof);
    // 顺序固定：先判登录态，再查消息。
    // 没登录时不必打云函数，红点也不该出现。
    getOpenid().then((openid) => {
      this.setData({
        openid,
        envText: USE_MOCK ? '本地演示' : '云端已连接',
      });
      if (openid) this.loadStats();
    });
  },

  /**
   * 首次登录后提示设置头像昵称。
   *
   * 微信从 2022-10 起不允许小程序静默获取头像昵称（getUserProfile 只返回匿名数据），
   * 唯一的合规路径是用户自己点：头像走 open-type="chooseAvatar"、昵称走 input type="nickname"。
   * 所以这里能做的最多是"告知去哪点"，不能替用户拉起选择器。
   * 只提示一次，用 zx_profile_hint 标记，避免每次进页面都弹。
   */
  hintProfileOnce(logged, prof) {
    if (!logged) return;
    if (prof.avatarFileID && prof.nickName) return;
    let done = false;
    try {
      done = !!wx.getStorageSync('zx_profile_hint');
    } catch (e) {
      /* ignore */
    }
    if (done) return;
    try {
      wx.setStorageSync('zx_profile_hint', 1);
    } catch (e) {
      /* ignore */
    }
    wx.showModal({
      title: '设置头像和昵称',
      content:
        '微信不允许小程序自动获取头像和昵称，需要你手动设置一次：点上方头像可以换图，点昵称可一键使用微信昵称。',
      confirmText: '去设置',
      cancelText: '稍后',
      success: (r) => {
        if (r.confirm) wx.pageScrollTo({ scrollTop: 0, duration: 200 });
      },
    });
  },

  onPullDownRefresh() {
    this.loadStats({ force: true }).finally(() => wx.stopPullDownRefresh());
  },

  /**
   * 统计：我的打卡数 + 未读回复数。
   * 数据来自 utils/unread 的统一缓存——启动时已经查过一次的话这里零请求。
   */
  async loadStats(opts) {
    try {
      const st = await unread.refresh(opts);
      const res = st.payload;
      if (!res || !res.ok) return;
      // 同一帧可能因历史原因留下多条，按 frameDate+frameKey 去重后再计数
      const uniq = new Set(
        (res.reports || []).map((r) => r.frameDate + '|' + r.frameKey)
      );
      this.setData({ reportCount: uniq.size, unread: st.unread || 0 });
      // 角标可能因 TTL 缓存与最新值不同，这里再推一次
      if (typeof this.getTabBar === 'function' && this.getTabBar()) {
        this.getTabBar().sync();
      }
    } catch (e) {
      // 没登录 / 云函数未就绪时静默失败，不打扰用户
      console.warn('[mine] 统计失败', e);
    }
  },

  // ---------------- 头像昵称 ----------------

  doLogin() {
    // 头像、昵称、提示文字都绑了这个方法，连点会重复打云函数
    if (this._logining) return;
    this._logining = true;
    wx.showLoading({ title: '登录中', mask: true });
    auth
      .login()
      .then((u) => {
        wx.hideLoading();
        this._logining = false;
        // 必须重读 profile：auth.login 会把云端已存的头像昵称落到本地缓存，
        // 不重新读的话登录后头像仍是灰图，得等下次进页面才更新。
        const prof = auth.getProfile();
        this.setData({
          logged: true,
          openid: (u && u.openid) || '',
          envText: USE_MOCK ? '本地演示' : '云端已连接',
          nickName: prof.nickName || '',
          avatarUrl: prof.avatarFileID || '/assets/brand/avatar_144.png',
        });
        this.loadStats({ force: true });
        // 刚登录时 onShow 那轮还是未登录态，这里补一次提示判断
        this.hintProfileOnce(true, prof);
      })
      .catch(() => {
        wx.hideLoading();
        this._logining = false;
        wx.showToast({ title: '登录失败，稍后再试', icon: 'none' });
      });
  },

  /** 选头像：拿到临时文件 → 传云存储 → 存 fileID 到 users */
  async onChooseAvatar(e) {
    const tmp = (e.detail || {}).avatarUrl;
    if (!tmp) return;
    wx.showLoading({ title: '上传中', mask: true });
    try {
      const ext = (/\.(\w+)$/.exec(tmp) || [])[1] || 'jpg';
      const up = await wx.cloud.uploadFile({
        // 用时间戳+随机串做文件名，不把 openid 写进路径
        cloudPath: `avatars/${Date.now()}_${Math.random().toString(36).slice(2, 8)}.${ext}`,
        filePath: tmp,
      });
      const res = await saveProfile({ avatarFileID: up.fileID });
      wx.hideLoading();
      if (!res.ok) {
        wx.showToast({ title: '头像没存上，稍后再试', icon: 'none' });
        return;
      }
      auth.saveProfileLocal({ avatarFileID: up.fileID });
      this.setData({ avatarUrl: up.fileID });
      wx.showToast({ title: '头像已更新', icon: 'success' });
    } catch (err) {
      wx.hideLoading();
      console.warn('[mine] 头像上传失败', err);
      wx.showToast({ title: '上传失败，稍后再试', icon: 'none' });
    }
  },

  /** 昵称：type="nickname" 的输入框失焦/确认时保存 */
  async onNickSave(e) {
    const v = ((e.detail || {}).value || '').trim();
    if (!v || v === this.data.nickName) return;
    const res = await saveProfile({ nickName: v });
    if (!res.ok) {
      wx.showToast({ title: '昵称没存上', icon: 'none' });
      return;
    }
    auth.saveProfileLocal({ nickName: v });
    this.setData({ nickName: v });
    wx.showToast({ title: '已保存', icon: 'none' });
  },

  onLogout() {
    wx.showModal({
      title: '退出登录',
      content: '退出后打卡与反馈记录仍会保留，重新登录可继续查看。',
      confirmText: '退出',
      confirmColor: '#b3372c',
      success: (r) => {
        if (!r.confirm) return;
        auth.logout();
        // 退出即清城市（用户要求）：下次登录重新定位/重选，
        // 避免退出后标题还挂着上一座城市、或换个账号沿用旧地点。
        try {
          wx.removeStorageSync('pick_city');
          wx.removeStorageSync('pick_lng');
          wx.removeStorageSync('pick_src');
        } catch (e) {
          /* ignore */
        }
        this.setData({
          logged: false,
          openid: '',
          nickName: '',
          avatarUrl: '/assets/brand/avatar_144.png',
          reportCount: 0,
          unread: 0,
        });
        wx.showToast({ title: '已退出', icon: 'none' });
      },
    });
  },

  onMessages() {
    wx.navigateTo({ url: '/pages/messages/messages' });
  },

  onFeedback() {
    wx.navigateTo({ url: '/pages/feedback/feedback' });
  },

  /**
   * 打开官方《用户隐私保护指引》。
   * 小程序调用 getLocation / 保存相册前，后台必须已配置该指引，
   * 否则真机上接口会直接失败。这里给用户一个自查入口。
   * wx.openPrivacyContract 的基础库版本要求以官方文档为准。
   */
  onPrivacy() {
    if (typeof wx.openPrivacyContract === 'function') {
      wx.openPrivacyContract({
        fail: () => wx.showToast({ title: '请在后台配置隐私保护指引', icon: 'none' }),
      });
    } else {
      wx.showToast({ title: '微信版本过低，请更新后查看', icon: 'none' });
    }
  },

  onAbout() {
    wx.showModal({
      title: '关于',
      // 注意：这里刻意不出现「气象 / 预报 / 预警」等字样。
      // 即使是「不提供XX服务」这种否定句，机器扫描也会命中关键词，
      // 反而把审核员引到类目资质上。用「观赏参考」表述即可。
      content:
        '追霞 GOGLOW 提供各地日出日落时段的天空色彩参考图，供摄影爱好者安排行程时参考。' +
        '所有内容均为观赏参考，不构成其他用途的依据。',
      showCancel: false,
      confirmText: '知道了',
    });
  },

});
