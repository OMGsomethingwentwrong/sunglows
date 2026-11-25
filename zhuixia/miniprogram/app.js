// app.js — 追霞 GOGLOW
const { CLOUD_ENV, USE_MOCK } = require('./utils/constants');
const auth = require('./utils/auth');
const unread = require('./utils/unread');

App({
  /** 是否已经历过首次 onShow（冷启动那一次要延后发请求，别跟首页抢） */
  _shown: false,

  globalData: {
    /** 云开发是否可用（false 时走本地 demo 数据） */
    cloudReady: false,
    /** 当前用户 openid，登录后填充 */
    openid: '',
    /** 未读消息状态（由 utils/unread.js 维护，全站共享） */
    msg: { unread: 0, at: 0, payload: null },
  },

  onLaunch() {
    if (USE_MOCK) {
      console.log('[app] 未配置云开发环境，使用本地 demo 数据');
      return;
    }
    if (!wx.cloud) {
      console.error('[app] 基础库过低，不支持云开发');
      return;
    }
    wx.cloud.init({ env: CLOUD_ENV, traceUser: true });
    this.globalData.cloudReady = true;
    console.log('[app] 云开发已初始化');
  },

  /**
   * 检查有没有新回复。
   * 顺序固定：**先判断登录态，再查消息**——没登录时 myFeedback 没有意义，
   * 一个请求都不该发。这一步放在 onShow 而不是 onLaunch：
   * 冷启动的 onShow 紧跟 onLaunch，延后 260ms 可以让首页清单先抢到首次请求。
   */
  onShow() {
    if (USE_MOCK) return;
    if (!auth.isLoggedIn()) {
      console.log('[app] 未登录，跳过未读检查');
      return;
    }
    const delay = this._shown ? 0 : 260;
    this._shown = true;
    setTimeout(() => {
      unread.refresh().then((st) => {
        console.log('[app] 未读检查完成 unread=' + st.unread);
      });
    }, delay);
  },
});
