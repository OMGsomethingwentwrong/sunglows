// pages/messages/messages.js — 我的消息：反馈与打卡记录 + 我们的回复
const { LEVELS } = require('../../utils/constants');
const { callMyFeedback } = require('../../utils/cloud');
const auth = require('../../utils/auth');
const unread = require('../../utils/unread');

const LEVEL_MAP = {};
LEVELS.forEach((l) => {
  LEVEL_MAP[l.value] = l.label;
});


function fmt(ts) {
  if (!ts) return '';
  const d = new Date(ts);
  if (isNaN(d.getTime())) return '';
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

Page({
  data: {
    logged: false,
    loading: true,
    err: '',
    items: [],
  },

  onShow() {
    this.setData({ logged: auth.isLoggedIn() });
    this.load();
  },

  onPullDownRefresh() {
    this.load().finally(() => wx.stopPullDownRefresh());
  },

  async load() {
    if (!auth.isLoggedIn()) {
      this.setData({ loading: false, items: [], err: '' });
      return;
    }
    this.setData({ loading: true, err: '' });
    try {
      const res = await callMyFeedback();
      if (!res || !res.ok) throw new Error((res && res.error) || 'fail');

      const items = [];

      (res.feedbacks || []).forEach((f) => {
        items.push({
          id: 'f_' + f._id,
          kind: 'feedback',
          kindText: '意见反馈',
          title: '我的反馈',
          content: f.content || '',
          time: fmt(f.createdAt),
          sortKey: +new Date(f.createdAt || 0),
          reply: f.reply || '',
          replyTime: fmt(f.replyAt),
        });
      });

      // 同一帧只留最新一条：历史原因（旧版每次点击都新增）会留下多条，
      // 展示多行「我报的是」没有意义，用户只关心最后报的是什么。
      const latestByFrame = {};
      (res.reports || []).forEach((r) => {
        const k = `${r.frameDate || ''}|${r.frameKey || ''}`;
        const ts = +new Date(r.updatedAt || r.createdAt || 0);
        if (!latestByFrame[k] || ts > latestByFrame[k].ts) latestByFrame[k] = { r, ts };
      });

      Object.keys(latestByFrame).forEach((k) => {
        const { r, ts } = latestByFrame[k];
        items.push({
          id: 'r_' + r._id,
          kind: 'report',
          kindText: '观霞打卡',
          title: `${r.frameDate || ''} ${String(r.frameKey || '').indexOf('dawn') > -1 ? '日出' : '日落'}` +
                 (r.city ? ` @ ${r.city}` : ''),
          content: '我报的是：' + (LEVEL_MAP[r.level] || '未填'),
          time: fmt(ts),
          sortKey: ts,
          reply: '',
          replyTime: '',
        });
      });

      items.sort((a, b) => b.sortKey - a.sortKey);
      this.setData({ items, loading: false });

      // 记下本次查看时间，并把 tabBar 角标与「我的」行红点一起归零。
      // 自定义 tabBar 下 wx.setTabBarBadge 无效，统一走 unread.markSeen()。
      unread.markSeen();
    } catch (e) {
      console.error('[messages] 加载失败', e);
      this.setData({ loading: false, err: '暂时取不到消息，下拉重试' });
    }
  },

  onGoIndex() {
    wx.switchTab({ url: '/pages/index/index' });
  },

  onGoFeedback() {
    wx.navigateTo({ url: '/pages/feedback/feedback' });
  },

  onLogin() {
    wx.showLoading({ title: '登录中', mask: true });
    auth
      .login()
      .then(() => {
        wx.hideLoading();
        this.load();
      })
      .catch(() => {
        wx.hideLoading();
        wx.showToast({ title: '登录失败，稍后再试', icon: 'none' });
      });
  },
});
