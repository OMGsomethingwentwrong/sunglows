// pages/feedback/feedback.js
//
// 强制登录：未登录不显示输入框，也不能提交。
// 注意：微信登录只拿得到 openid，**不是联系方式**（不能打电话、不能加微信）。
// 所以额外给一个选填的联系方式框，用户自己填才能被回复。
const { submitFeedback } = require('../../utils/cloud');
const auth = require('../../utils/auth');

const MAX_LEN = 300;
const CONTACT_MAX = 40;

Page({
  data: {
    logged: false,
    logging: false,

    content: '',
    len: 0,
    maxLen: MAX_LEN,

    contact: '',
    contactMax: CONTACT_MAX,

    submitting: false,
    done: false,
    page: 'pages/index/index',
    frameKey: '',
  },

  onLoad(query) {
    if (query && query.frameKey) this.setData({ frameKey: query.frameKey });
    // 微信登录拿不到微信号（只给 openid），所以只能「记住上次填过的」，
    // 下次进来自动带出，减少重复输入
    const saved = wx.getStorageSync('my_contact');
    this.setData({
      logged: auth.isLoggedIn(),
      contact: saved || '',
    });
  },

  onShow() {
    const logged = auth.isLoggedIn();
    if (logged !== this.data.logged) this.setData({ logged });
  },

  onLogin() {
    if (this.data.logging) return;
    this.setData({ logging: true });
    auth
      .login()
      .then(() => {
        this.setData({ logged: true, logging: false });
        wx.showToast({ title: '已登录', icon: 'success' });
      })
      .catch((err) => {
        console.error('[feedback] 登录失败', err);
        this.setData({ logging: false });
        wx.showToast({ title: '登录失败，稍后再试', icon: 'none' });
      });
  },

  onInput(e) {
    const v = e.detail.value || '';
    this.setData({ content: v, len: v.length });
  },

  onContactInput(e) {
    this.setData({ contact: e.detail.value || '' });
  },

  async onSubmit() {
    if (!this.data.logged) {
      wx.showToast({ title: '请先登录', icon: 'none' });
      return;
    }
    const content = (this.data.content || '').trim();
    if (content.length < 2) {
      wx.showToast({ title: '写两句再提交吧', icon: 'none' });
      return;
    }
    if (this.data.submitting) return;
    this.setData({ submitting: true });

    try {
      const res = await submitFeedback({
        content,
        contact: (this.data.contact || '').trim(),
        page: this.data.page,
        frameKey: this.data.frameKey,
      });
      if (res && res.ok) {
        const c = (this.data.contact || '').trim();
        if (c) wx.setStorageSync('my_contact', c);
        this.setData({ done: true });
      } else {
        wx.showToast({ title: '没提交上，稍后再试', icon: 'none' });
      }
    } catch (err) {
      console.error('[feedback] 提交失败', err);
      wx.showToast({ title: '没提交上，稍后再试', icon: 'none' });
    } finally {
      this.setData({ submitting: false });
    }
  },

  onBack() {
    wx.navigateBack({
      fail: () => wx.switchTab({ url: '/pages/index/index' }),
    });
  },
});
