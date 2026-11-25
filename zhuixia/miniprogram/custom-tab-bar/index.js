// custom-tab-bar/index.js — 自定义 tabBar
//
// 为什么要自定义：原生 tabBar 的文字字号/字重不可调，
// 而产品要求「火烧云地图 / 我的」与页面标题同级别（32rpx / 700）。
// 自定义后可以完全按设计走，代价是每个 tab 页 onShow 要同步 selected。
//
// 重要：自定义 tabBar 下 wx.setTabBarBadge / removeTabBarBadge **完全无效**，
// 角标只能自己画。所以这里加 badge 字段，由 sync() 从 globalData 读未读数。
Component({
  data: {
    selected: 0,
    hidden: false,   // 全屏看图时隐藏，否则会盖住底部按钮
    badge: 0,        // 「我的」右上角未读角标，0 不显示
    list: [
      { path: '/pages/index/index', text: '火烧云地图' },
      { path: '/pages/mine/mine', text: '我的' },
    ],
  },

  lifetimes: {
    attached() {
      this.sync();
    },
  },

  methods: {
    /**
     * 同步选中态与未读角标。
     * @param {number} [selected] 传了就一并设高亮，不传只刷角标
     */
    sync(selected) {
      const app = getApp();
      const m = (app && app.globalData && app.globalData.msg) || {};
      const d = { badge: m.unread || 0 };
      if (typeof selected === 'number') d.selected = selected;
      this.setData(d);
    },

    onTap(e) {
      const i = Number(e.currentTarget.dataset.i);
      if (i === this.data.selected) return;
      const item = this.data.list[i];
      if (!item) return;
      wx.switchTab({ url: item.path });
    },
  },
});
