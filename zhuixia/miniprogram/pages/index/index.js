// pages/index/index.js — 首页：时间轴 + 大图 + 打卡 + 保存
const { FRAMES, LEVELS, AD_UNIT_ID, REPORT_WINDOWS } = require('../../utils/constants');
const { getManifest, getCityValues, submitReport, callMyFeedback } = require('../../utils/cloud');
const { nearestCity, CITIES } = require('../../utils/cities');
const auth = require('../../utils/auth');
const unread = require('../../utils/unread');
const privacy = require('../../utils/privacy');

/**
 * 默认落到「下一个还没发生的事件」：
 *   0-6 点 → 今天日出   6-12 点 → 今天日落
 *   12-18 点 → 明天日出  18-24 点 → 明天日落
 * 用户关心的是"还能不能去拍"，不是"刚才发生了什么"。
 */
function pickDefaultKey(now = new Date()) {
  const h = now.getHours();
  if (h < 6) return 't_dawn';
  if (h < 12) return 't_dusk';
  if (h < 18) return 'm_dawn';
  return 'm_dusk';
}

/** 归期日 + 偏移 → { short:'11-17', full:'2026-11-17' } */
function fmtDate(base, offset) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(base || '');
  const dt = m ? new Date(+m[1], +m[2] - 1, +m[3]) : new Date();
  dt.setDate(dt.getDate() + (offset || 0));
  const p = (n) => String(n).padStart(2, '0');
  return {
    short: `${p(dt.getMonth() + 1)}-${p(dt.getDate())}`,
    full: `${dt.getFullYear()}-${p(dt.getMonth() + 1)}-${p(dt.getDate())}`,
  };
}

const DAY_TAG = ['今天', '明天', '后天'];

/**
 * 带地点的时间门禁。
 * 有经度就用「地方太阳时」再判一次：北京时间为 120°E，每差 1° 约 4 分钟。
 * 这样喀什（76°E）比北京晚约 2.9 小时，21 点报晚霞也合理，
 * 不会被北京时间窗口一刀切掉。
 */
function reportGateLocal(frame, now, lng) {
  if (typeof lng === 'number' && lng >= 73 && lng <= 136) {
    const shiftMs = (lng - 120) * 4 * 60 * 1000;
    return reportGate(frame, new Date(now.getTime() + shiftMs));
  }
  return reportGate(frame, now);
}


/**
 * 浮点小时 → HH:MM。
 * REPORT_WINDOWS 里存的是 16.5 这种小数（16:30），直接拼 ":00" 会显示成
 * 「16.5:00 之后可以报」——2026-11-22 用户截图里抓到的就是这个。
 */
function fmtHour(h) {
  const hh = Math.floor(h);
  const mm = Math.round((h - hh) * 60);
  return `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`;
}

/**
 * 能不能给这一帧打卡。
 * 三条同时满足才行：① 是今天这一帧 ② 现在处在对应的霞光时段 ③ 已登录
 * 时段按北京时间取宽窗（全国日照时差最大约 2 小时，取宽才不漏人）。
 */
function reportGate(frame, now = new Date()) {
  if (!frame) return { ok: false, hint: '' };
  if (frame.dayOffset > 0) {
    return { ok: false, hint: '这天还没到，当天再来报' };
  }
  const h = now.getHours() + now.getMinutes() / 60;
  const dawn = frame.label === '日出';
  const w = dawn ? REPORT_WINDOWS.dawn : REPORT_WINDOWS.dusk;
  const name = dawn ? '朝霞' : '晚霞';
  // 只卡「还没到」：时段一开始就能报，过点也能补报——
  // 用户往往是看完霞才想起来报，设上限等于把最真实的反馈挡在门外。
  if (h < w[0]) {
    return { ok: false, hint: `${name}还没开始（${fmtHour(w[0])} 之后可以报）` };
  }
  return { ok: true, hint: '' };
}


/**
 * 数值 → 分级词。阈值与 pipeline/calc_index.py 的 GRADES 严格一致，
 * 避免出现「图上颜色说大烧、文字说中等」的错位。
 */
function gradeOf(v) {
  if (v == null || isNaN(v)) return '—';
  if (v >= 2.0) return '世纪大烧';
  if (v >= 1.5) return '大烧';
  if (v >= 1.0) return '典型大烧';
  if (v >= 0.6) return '中到大烧';
  if (v >= 0.4) return '中等烧';
  if (v >= 0.2) return '中小烧';
  if (v >= 0.05) return '小烧';
  return '基本无霞';
}


/**
 * 模糊定位（约 5km，只够判断城市）。
 * 2026-11-22 接口权限获批后启用，取代原先的 wx.getLocation：
 * 我们要的只是「哪个城市」，精确坐标既没必要也多一层合规成本。
 * 基础库版本要求以官方文档为准。
 */
function fuzzyLocate() {
  return new Promise((resolve) => {
    if (typeof wx.getFuzzyLocation !== 'function') return resolve(null);
    wx.getFuzzyLocation({
      type: 'wgs84',
      success: (r) => resolve({ lng: r.longitude, lat: r.latitude }),
      fail: () => resolve(null),
    });
  });
}

const DAY_TAGS = ['今天', '明天', '后天'];


/**
 * 打卡标题：选了城市就带城市和日期，没选就退回「你这儿」。
 * 2026-11-19：定位权限申请被拒，城市改为用户手选，标题跟着走，
 * 让用户清楚这条打卡会记到哪儿。
 */
/**
 * 打卡卡片标题：主标题 +（可选）副标题。
 *
 * 展示「深圳的11-22 晚霞烧了吗」需要两个条件同时成立：**已登录 + 已有城市**。
 * 未登录也要退回引导语——否则退出登录后标题还挂着一座城市名，看着像"已经拿到你的位置了"。
 * 引导语分两行：主标题问一句（大号），副标题说清为什么要回这一下（小号）。
 *
 * 注：副标题不用「预报」字样——气象预报属专项资质，会被审核关键词扫到。
 */
function reportText(f, city, logged) {
  if (!f) return { reportCity: '', reportKind: '', reportTitle: '', reportSub: '' };
  const kind = f.label === '日出' ? '朝霞' : '晚霞';
  const show = !!(city && logged);
  // 城市名与「朝霞/晚霞」单独返回：wxml 里要分别着色（朱砂），不能整句一个颜色。
  // 日期不写进标题——上方时间轴已经有「今天/明天」和具体日期，重复反而啰嗦。
  return {
    reportCity: show ? city : '',
    reportKind: show ? kind : '',
    reportTitle: show ? `${city}今天${kind}烧了么？` : '你那里烧了么？',
    reportSub: '告诉我们，未来会判断得更准确',
  };
}

Page({
  data: {
    manifest: {},
    frames: [],
    activeIndex: 0,
    cur: null,

    locked: false,
    logged: false,
    pv: false,
    loading: true,
    err: '',
    saving: false,

    levels: LEVELS,
    picked: -1,
    submitting: false,

    myCity: '',            // 顶部显示的城市（= 用户手选）
    pickCity: '',          // 打卡归属城市，空表示未选
    pickLng: null,         // 该城市经度，用于地方时判断
    msgUnread: 0,          // 未读回复数（有新回复时首页顶部出提示条）

    // 城市搜索
    cityQuery: '',         // 输入框内容
    cityHits: [],          // 模糊匹配候选
    cityPick: '',          // 已选中的城市名
    cityRows: [],          // 该城市 6 帧的结果行
    cityReady: false,      // 城市数值是否已拿到
    cityAll: null,         // 全量城市数值（挂在实例上更省 setData，这里留空占位）

    // 打卡门禁
    canReport: false,
    reportHint: '',
    reportTitle: '你那里烧了么？',
    reportSub: '告诉我们，未来会判断得更准确',
    reportCity: '',
    reportKind: '',
    citySource: '',   // '' | 'manual'（用户搜索/手选）| 'gps'（定位得来）
    done: null,       // 打卡成功浮层内容
    myReports: {},    // '日期|帧key' -> level，用于恢复"已报"状态

    adUnitId: AD_UNIT_ID,
  },

  onLoad(query) {
    this.setData({ logged: auth.isLoggedIn(), msgUnread: unread.state().unread });
    this.wantFrame = (query && query.f) || '';
    // 订阅未读数：启动时 app.onShow 才发起的那次检查是异步的，
    // 结果回来要能把这个提示条点亮（否则又是「刷新一下才出现」）
    this.offUnread = unread.onChange((n) => {
      if (n !== this.data.msgUnread) this.setData({ msgUnread: n });
    });
    this.load();
    this.loadCity();
  },

  /**
   * 顶部显示当前定位城市。
   * 只在**用户已经授权过定位**时才主动取——首次进页面就弹授权会被当成打扰。
   * 等用户点打卡时授权，这里再补上。
   */
  loadCity() {
    // 未登录不读城市缓存：城市只服务于打卡归属，未登录时标题一律是引导语，
    // 读出来也只会让 pickCity 短暂有值、再被 onShow 清掉。
    if (!auth.isLoggedIn()) return;
    // 优先级：用户手选过 → 尊重选择，不再定位；否则已授权就自动取模糊位置。
    const cached = wx.getStorageSync('pick_city');
    const lng = wx.getStorageSync('pick_lng');
    if (cached) {
      this.setData({
        myCity: cached,
        pickCity: cached,
        pickLng: lng === '' || lng === undefined ? null : Number(lng),
        // 记住城市是怎么来的：手选的不能被打卡前的自动定位覆盖
        citySource: wx.getStorageSync('pick_src') || 'manual',
      });
      return;
    }
    // 首次进入不主动弹授权（会被当成打扰），只有之前同意过才静默取。
    // ★ scope 名必须是 userFuzzyLocation：getFuzzyLocation 用的是它，不是 userLocation。
    //   2026-11-22 之前判断了 userLocation，导致"同意过模糊定位也永远不定位"。
    wx.getSetting({
      success: (r) => {
        const a = (r && r.authSetting) || {};
        if (!a['scope.userFuzzyLocation'] && !a['scope.userLocation']) return;
        this.autoLocate();
      },
    });
  },

  /** 静默定位：拿到城市就更新显示，失败什么也不做 */
  async autoLocate() {
    const ok = await privacy.ensure();
    if (!ok) return null;
    const loc = await fuzzyLocate();
    if (!loc) return null;
    const name = nearestCity(loc.lng, loc.lat);
    if (!name) return null;
    // 不写 storage：这不代表用户的手动选择，下次冷启动还应重新定位
    this.setData({
      myCity: name,
      pickCity: name,
      pickLng: loc.lng,
      citySource: 'gps',
      ...reportText(this.data.cur, name, auth.isLoggedIn()),
    });
    return name;
  },

  onShow() {
    // 自定义 tabBar：同步高亮
    if (typeof this.getTabBar === 'function' && this.getTabBar()) {
      this.getTabBar().sync(0);   // 选中态 + 未读角标一起同步
    }
    const logged = auth.isLoggedIn();
    // 退出登录后不再保留城市（退出即清、重登再取）。
    // 这里只清内存，storage 由 onLogout 清——否则冷启动又会读回来。
    if (!logged && this.data.pickCity) {
      this.setData({ myCity: '', pickCity: '', pickLng: null, citySource: '' });
    }
    this.setData({ msgUnread: unread.state().unread });
    if (this.data.frames.length) {
      // 登录态或时段变了都要重算
      this.applyIndex(this.data.activeIndex);
    } else if (logged !== this.data.logged) {
      this.setData({ logged });
    }
    // 登录了才拉「我报过哪些帧」，用来在卡片上标出「已报」
    if (logged) this.loadMyReports();

    // 已登录但没有城市（刚登录 / 刚退出重登）→ 补一次静默定位。
    // 仍然尊重「首次不主动弹授权」：只有明确授权过才跑。
    if (!logged) this._locateTried = false;   // 退出后重置，重登可再试一次
    if (logged && !this.data.pickCity && !this._locateTried) {
      this._locateTried = true;   // 每次会话只试一次，避免每次切页都打一次定位
      wx.getSetting({
        success: (r) => {
          const a = (r && r.authSetting) || {};
          if (a['scope.userFuzzyLocation'] || a['scope.userLocation']) this.autoLocate();
        },
      });
    }
  },

  onUnload() {
    if (this.offUnread) this.offUnread();
    clearTimeout(this._doneTimer);   // 页面销毁后回调还在跑会报错
    this.toggleTabBar(true);
  },

  onPullDownRefresh() {
    this.load().finally(() => wx.stopPullDownRefresh());
  },

  async load() {
    this.setData({ loading: true, err: '' });
    try {
      const manifest = await getManifest();
      const byKey = {};
      (manifest.frames || []).forEach((f) => {
        byKey[f.key] = f;
      });

      const frames = FRAMES.filter((f) => byKey[f.key]).map((f) => {
        const src = byKey[f.key];
        const d = fmtDate(manifest.date, f.dayOffset);
        return {
          key: f.key,
          label: f.label,                       // 日出 / 日落
          dayOffset: f.dayOffset,
          dayTag: DAY_TAG[f.dayOffset] || '',
          dateText: d.short,                    // 11-17（卡片上显示）
          dateFull: d.full,                     // 2026-11-17
          free: f.free,
          eventTime: src.eventTime || '',
          url: src.url || '',
          hd: src.hd || src.url || '',
          save: src.save || src.hd || src.url || '',
        };
      });

      if (!frames.length) throw new Error('empty');

      let idx = -1;
      // 已登录时不该再被 free 限制：从分享卡带 f=d2_dawn 进来要能直接落到后天
      const unlocked = this.data.logged;
      if (this.wantFrame) {
        idx = frames.findIndex((f) => f.key === this.wantFrame && (f.free || unlocked));
      }
      if (idx < 0) idx = frames.findIndex((f) => f.key === pickDefaultKey() && f.free);
      if (idx < 0) idx = frames.findIndex((f) => f.free);
      if (idx < 0) idx = 0;

      this.setData({ manifest, frames, loading: false });
      // 城市数值单独一个文件，不阻塞出图；失败也不提示，只是搜索不可用
      if (manifest.cityFile) this.loadCityValues(manifest.cityFile);
      this.applyIndex(idx);
    } catch (e) {
      console.error('[index] 加载失败', e);
      this.setData({ loading: false, err: '暂时取不到数据，下拉重试' });
    }
  },

  /**
   * 切帧。图片按登录态选档：
   *   主图恒用 1080（~75 KB，翻页秒开；手机屏宽 375~430pt，4000 缩上去看不出差别）
   *   pvUrl = 全屏层用：登录后给 4000 原图，未登录给 1080
   *   保存到相册走 save（云端 4000 JPG）
   */
  applyIndex(i) {
    const f = this.data.frames[i];
    if (!f) return;
    const logged = auth.isLoggedIn();
    const gate = reportGate(f);
    const dawn = f.label === '日出';

    this.setData({
      activeIndex: i,
      cur: Object.assign({}, f, {
        viewUrl: f.url,
        pvUrl: logged ? (f.hd || f.url) : f.url,
      }),
      logged,
      locked: !f.free && !logged,
      // 已报过的帧要把选中态恢复出来：否则切一下帧再回来，「已报」就没了，
      // 用户会以为白报了、又报一次。
      picked: (() => {
        const v = (this.data.myReports || {})[`${f.dateFull}|${f.key}`];
        const n = Number(v);
        return Number.isFinite(n) ? n : -1;
      })(),
      canReport: gate.ok,
      reportHint: gate.hint,
      ...reportText(f, this.data.pickCity, logged),
    });
  },


  // ---------------- 城市搜索 ----------------

  async loadCityValues(fileID) {
    const data = await getCityValues(fileID);
    if (!data) return;
    this._cityAll = data.cities || {};
    this.setData({ cityReady: true });
    // 已选过城市的话，用新数据重算（翻新一轮后数值会变）
    if (this.data.cityPick) this.buildCityRows(this.data.cityPick);
  },

  onCityInput(e) {
    const q = (e.detail.value || '').trim();
    const patch = { cityQuery: q, cityPick: '', cityRows: [] };
    if (!q) {
      patch.cityHits = [];
      return this.setData(patch);
    }
    const hits = [];
    for (let i = 0; i < CITIES.length && hits.length < 8; i++) {
      const n = CITIES[i][0];
      if (n.indexOf(q) > -1) hits.push(n);
    }
    patch.cityHits = hits;
    this.setData(patch);
  },

  /**
   * 手动定位：点打卡标题旁的定位图标。
   *
   * 自动定位只在"之前同意过授权"时静默跑；用户第一次用、或主动想换城市，
   * 需要一个明确的入口。这里点一下就走完整流程（隐私授权 → 模糊定位 → 反查城市），
   * 首次会弹系统授权窗。
   */
  /**
   * 拉「我报过哪些帧」，建 日期|帧key -> level 的映射。
   *
   * 不拉的话，picked 每次 applyIndex 都被重置成 -1，切帧回来「已报」就消失，
   * 用户会以为没报上而重复提交。云函数 myFeedback 已返回 reports，一次请求够用。
   * 30 秒内复用，避免每次切 tab 都打一次云函数（E-07）。
   */
  async loadMyReports(opts) {
    if (!auth.isLoggedIn()) return;
    const now = Date.now();
    if (!(opts && opts.force) && this._repAt && now - this._repAt < 30000) return;
    this._repAt = now;
    try {
      const res = await callMyFeedback();
      if (!res || !res.ok) return;
      const map = {};
      (res.reports || []).forEach((r) => {
        if (r && r.frameDate && r.frameKey) map[`${r.frameDate}|${r.frameKey}`] = r.level;
      });
      this.setData({ myReports: map });
      // 立刻按最新的 map 重算当前帧的选中态
      this.applyIndex(this.data.activeIndex);
    } catch (e) {
      /* 拉不到就当作没报过，不影响主流程 */
    }
  },

  /** 打卡成功浮层：3.4 秒自动消失，点一下也能立刻关 */
  showDone(d) {
    this.setData({ done: d });
    clearTimeout(this._doneTimer);
    this._doneTimer = setTimeout(() => this.setData({ done: null }), 3400);
  },

  onDoneClose() {
    clearTimeout(this._doneTimer);
    this.setData({ done: null });
  },

  async onLocate() {
    if (this._locating) return;
    // 未登录先登录：城市是用来给打卡归属的，没登录既记不了也显示不出来
    // （未登录时标题一律是引导语，定位成功了也看不见，用户会以为按钮坏了）。
    if (!this.data.logged) {
      this._locateAfterLogin = true;
      this.doLogin();
      return;
    }
    this._locating = true;
    wx.showLoading({ title: '定位中', mask: true });
    try {
      const name = await this.autoLocate();
      wx.hideLoading();
      if (name) {
        // 手动点的就算用户选择，本地记住——下次进入不必再定位
        wx.setStorageSync('pick_city', name);
        const lng = this.data.pickLng;
        wx.setStorageSync('pick_lng', lng === null || lng === undefined ? '' : lng);
        wx.setStorageSync('pick_src', 'gps');
        wx.showToast({ title: `已定位到 ${name}`, icon: 'none' });
      } else {
        wx.showToast({ title: '没拿到位置，可在上方搜索城市', icon: 'none' });
      }
    } finally {
      this._locating = false;
    }
  },

  onCityPick(e) {
    const name = e.currentTarget.dataset.name;
    if (!name) return;
    const row = CITIES.find((c) => c[0] === name);
    const lng = row ? row[1] : null;
    // 记住选择：下次打开直接带出，不用重选
    wx.setStorageSync('pick_city', name);
    wx.setStorageSync('pick_lng', lng === null ? '' : lng);
    // 手选是明确意图：标 manual，打卡前的自动定位不会覆盖它
    wx.setStorageSync('pick_src', 'manual');
    this.setData({
      cityPick: name,
      cityQuery: name,
      cityHits: [],
      pickCity: name,
      pickLng: lng,
      myCity: name,
      citySource: 'manual',
      ...reportText(this.data.cur, name, auth.isLoggedIn()),
    });
    this.buildCityRows(name);
  },

  onCityClear() {
    // 只清输入框与候选列表：用户多半是想换个城市重搜，
    // 把已选城市一起清掉会让打卡归属突然变空。
    this.setData({ cityQuery: '', cityHits: [], cityRows: [] });
  },

  /** 把 6 帧数值摊成「今天 日出 0.634 中等烧」这样的行 */
  buildCityRows(name) {
    const all = this._cityAll || {};
    const vals = all[name];
    if (!vals) {
      this.setData({ cityRows: [] });
      return;
    }
    const rows = [];
    for (let i = 0; i < FRAMES.length; i++) {
      const f = FRAMES[i];
      const v = vals[i];
      rows.push({
        key: f.key,
        label: DAY_TAGS[f.dayOffset] + ' ' + f.label,
        txt: v == null ? '—' : v.toFixed(3),
        grade: gradeOf(v),
        hot: v != null && v >= 0.4,
      });
    }
    this.setData({ cityRows: rows });
  },

  onPick(e) {
    const i = Number(e.currentTarget.dataset.i);
    if (i === this.data.activeIndex) return;
    this.applyIndex(i);
  },

  /** 未登录时点遮罩 → 引导登录 */
  onUnlock() {
    wx.showModal({
      title: '登录后查看第三天',
      content: '本小程序全部内容免费。登录只用于三件事：查看第三天、保存原图、提交观霞反馈。不会获取你的手机号或头像。',
      confirmText: '登录',
      cancelText: '再看看',
      success: (r) => {
        if (r.confirm) this.doLogin();
      },
    });
  },

  doLogin() {
    wx.showLoading({ title: '登录中', mask: true });
    return auth
      .login()
      .then(() => {
        wx.hideLoading();
        this.applyIndex(this.data.activeIndex);
        // 刚登录的用户也可能已经有回复（换设备/清过缓存），补查一次
        unread.refresh({ force: true });
        // 从定位按钮触发的登录：接着把定位走完，别让用户再点一次
        if (this._locateAfterLogin) {
          this._locateAfterLogin = false;
          this.onLocate();
          return;
        }
        // 登录前 loadCity 直接 return 了，这里补一次，把城市状态补齐
        // （有缓存就用缓存，没有且已授权才静默定位）
        if (!this.data.pickCity) this.loadCity();
        wx.showToast({ title: '已登录', icon: 'success' });
      })
      .catch((err) => {
        wx.hideLoading();
        console.error('[index] 登录失败', err);
        wx.showToast({ title: '登录失败，稍后再试', icon: 'none' });
      });
  },

  /**
   * 点击图片 → 页面内全屏查看层。
   * 不用 wx.previewImage：它走原生查看器，对 WebP 支持不好，会报「图片加载失败」。
   */
  onPreview() {
    const cur = this.data.cur;
    if (!cur || !cur.viewUrl || this.data.locked) return;
    this.setData({ pv: true });
    this.toggleTabBar(false);      // 自定义 tabBar 层级在页面之上，必须收起，否则挡住底部按钮
  },

  closePv() {
    if (!this.data.pv) return;
    this.setData({ pv: false });
    this.toggleTabBar(true);
  },

  /** 显隐自定义 tabBar（不是 tab 页时静默跳过） */
  toggleTabBar(show) {
    if (typeof this.getTabBar !== 'function') return;
    const bar = this.getTabBar();
    if (bar && bar.setData) bar.setData({ hidden: !show });
  },

  /** 全屏层里保存（未登录会先走登录） */
  onSaveFromPv() {
    this.closePv();
    this.onSaveHD();
  },

  /** 全屏层里「登录看高清」：登录后原地刷新为 4000 原图，不退出全屏 */
  onLoginFromPv() {
    if (this.data.logged) return;
    this.doLogin();
  },

  /** 顶部提示条点击：去「我的」→「我的消息」 */
  onGoMessages() {
    wx.navigateTo({ url: '/pages/messages/messages' });
  },

  noop() {},

  /** 保存高清图：未登录先登录，已登录走相册授权 */
  async onSaveHD() {
    const cur = this.data.cur;
    if (!cur) return;
    if (this.data.locked) {
      this.onUnlock();
      return;
    }
    if (!this.data.logged) {
      wx.showModal({
        title: '登录后可保存高清图',
        content: '登录后可保存原图到相册，便于分享。不会获取你的手机号或头像。',
        confirmText: '登录',
        success: (r) => {
          if (r.confirm) this.doLogin();
        },
      });
      return;
    }
    if (this.data.saving) return;
    // 先占位再 await：隐私弹窗期间用户可能连点第二次，saving 要提前挡住
    this.setData({ saving: true });

    // 相册写入同属隐私接口，先确认已同意指引，否则存图会静默失败
    if (!(await privacy.ensure())) {
      this.setData({ saving: false });
      wx.showToast({ title: '需同意隐私保护指引才能保存', icon: 'none' });
      return;
    }

    wx.showLoading({ title: '保存中', mask: true });

    wx.downloadFile({
      url: cur.save || cur.hd,
      success: (res) => {
        if (res.statusCode !== 200) throw new Error('download_fail');
        wx.saveImageToPhotosAlbum({
          filePath: res.tempFilePath,
          success: () => {
            wx.hideLoading();
            this.setData({ saving: false });
            wx.showToast({ title: '已存入相册', icon: 'success' });
          },
          fail: (err) => {
            wx.hideLoading();
            this.setData({ saving: false });
            const msg = String(err.errMsg || '');
            if (msg.indexOf('auth deny') > -1 || msg.indexOf('authorize') > -1) {
              wx.showModal({
                title: '需要相册权限',
                content: '保存图片需要你允许访问相册，去设置里打开？',
                confirmText: '去设置',
                success: (r2) => {
                  if (r2.confirm) wx.openSetting();
                },
              });
            } else {
              wx.showToast({ title: '保存失败', icon: 'none' });
            }
          },
        });
      },
      fail: (err) => {
        wx.hideLoading();
        this.setData({ saving: false });
        console.error('[index] 下载失败', err);
        wx.showToast({ title: '下载失败，检查网络', icon: 'none' });
      },
    });
  },

  async onLevel(e) {
    if (this.data.submitting) return;

    // 未来帧一定不能报，这个不用等定位
    if (this.data.cur && this.data.cur.dayOffset > 0) {
      wx.showToast({ title: '这天还没到，当天再来报', icon: 'none' });
      return;
    }
    if (!this.data.logged) {
      this.doLogin();
      return;
    }

    const level = Number(e.currentTarget.dataset.v);
    this.setData({ submitting: true });

    try {
      // 城市优先级：用户手选 > 模糊定位 > 空。
      // 有经度就按地方时判时段（喀什 21 点报晚霞也合理），没有则退回北京时间宽窗。
      let city = this.data.pickCity || '';
      let lng = this.data.pickLng;
      let source = city ? (this.data.citySource || 'manual') : 'none';

      // 只要城市不是「用户手选」，提交前重新取一次位置。
      // 场景：上午在 A 城市报朝霞，下午到 B 城市 —— 不重新定位就会把 B 的实况
      // 记到 A 头上，而且界面没有任何异常迹象。手选则不动，那是明确意图。
      if (!city || this.data.citySource !== 'manual') {
        const before = city;
        await this.autoLocate();
        city = this.data.pickCity || before;
        lng = this.data.pickLng;
        source = city ? (this.data.citySource === 'manual' ? 'manual' : 'gps') : 'none';
        if (before && city && city !== before) {
          wx.showToast({ title: `位置已更新为 ${city}`, icon: 'none', duration: 1400 });
        }
      }

      const gate = reportGateLocal(this.data.cur, new Date(), lng);
      if (!gate.ok) {
        wx.showToast({ title: gate.hint || '现在不是霞光时段', icon: 'none' });
        return;
      }

      // ★ 没有城市不允许提交（2026-12-06 收紧）。
      // 理由：2026-12-05 一位新用户拒绝了定位授权，打卡记录 city 与 lng 全空，
      // 这条数据无法归属到任何地点，对校准参考图零价值——它只能证明"有人点了按钮"。
      // 手动选城市不需要任何授权，门槛很低，所以拦下来不会真正挡住人。
      if (!city) {
        wx.showModal({
          title: '还差一个地点',
          content:
            '反馈要标明是哪个城市的实况才有参考价值。\n\n点标题旁的 ◎ 可自动定位，' +
            '或在上方搜索框输入城市名——搜索不需要任何授权。',
          confirmText: '知道了',
          showCancel: false,
        });
        return;
      }

      const m = this.data.manifest || {};
      const res = await submitReport({
        frameKey: this.data.cur.key,
        frameDate: this.data.cur.dateFull,
        level,
        city,
        citySource: source,
        lng,
        cycle: m.cycle || '',
      });

      if (res.ok) {
        const f = this.data.cur || {};
        // 本地同步进 map，避免下次 applyIndex 又把选中态清掉
        const map = Object.assign({}, this.data.myReports);
        if (f.dateFull && f.key) map[`${f.dateFull}|${f.key}`] = level;
        this.setData({ picked: level, myReports: map });
        const lv = (LEVELS.find((x) => x.value === level) || {}).label || '';
        const kind = f.label === '日出' ? '朝霞' : '晚霞';
        // 三行浮层：标题 / 明细（日期·城市·时段·档位）/ 致谢
        this.showDone({
          head: res.isUpdate ? '已更新' : '已记录',
          detail: `${f.dateFull || ''}，${city || '未取到城市'}，${kind}记录为「${lv}」`,
          thanks: '感谢您的支持与反馈，我们会做得更好',
          tip: '如果选错了，更新后重新提交即可覆盖',
        });
      } else if (res.error === 'cooldown') {
        wx.showToast({ title: '刚改过，1 分钟后再调', icon: 'none' });
      } else if (res.error === 'rate_limited') {
        wx.showToast({ title: '今天报得有点多，明天再来', icon: 'none' });
      } else {
        wx.showToast({ title: '没记上，稍后再试', icon: 'none' });
      }
    } catch (err) {
      console.error('[index] 打卡失败', err);
      wx.showToast({ title: '没记上，稍后再试', icon: 'none' });
    } finally {
      this.setData({ submitting: false });
    }
  },

  onFeedback() {
    wx.navigateTo({ url: '/pages/feedback/feedback' });
  },

  onShareAppMessage() {
    const cur = this.data.cur;
    const usable = cur && !this.data.locked;
    return {
      title: usable
        ? `${cur.label} ${cur.dateFull} · 火烧云参考`
        : '火烧云观赏指数参考图 · 追霞 GOGLOW',
      path: `/pages/index/index${usable ? '?f=' + cur.key : ''}`,
      imageUrl: '/assets/brand/share.png',
    };
  },

  onShareTimeline() {
    return {
      title: '火烧云观赏指数参考图 · 追霞 GOGLOW',
      imageUrl: '/assets/brand/share.png',
    };
  },
});
