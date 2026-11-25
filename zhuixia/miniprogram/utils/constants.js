// constants.js — 全局常量与本地演示数据
//
// 【上线前必改】CLOUD_ENV 填云开发环境 ID（形如 zhuixia-3gxxxxxx）。
// 留空时整个小程序走 assets/demo 下的本地图，方便没有云环境也能先跑通交互。

const CLOUD_ENV = 'cloud1-d3gajgk648c15cfa7';   // 云开发环境 ID
const USE_MOCK = !CLOUD_ENV;

// 六帧：今天/明天/后天 × 日出日落，顺序即时间轴顺序。
// free=false 的帧需要登录才能查看（今天/明天 4 帧直接看；第 3 天起要登录解锁）。
// 注意：全部内容免费，登录只是门槛，不是付费。
const FRAMES = [
  { key: 't_dawn', label: '日出', dayOffset: 0, free: true },
  { key: 't_dusk', label: '日落', dayOffset: 0, free: true },
  { key: 'm_dawn', label: '日出', dayOffset: 1, free: true },
  { key: 'm_dusk', label: '日落', dayOffset: 1, free: true },
  { key: 'd2_dawn', label: '日出', dayOffset: 2, free: false },
  { key: 'd2_dusk', label: '日落', dayOffset: 2, free: false },
];

// 打卡四档。颜色直接取地图色阶（pipeline/render_map.py 的 BANDS），
// 让用户在打卡时看到的就是图上那套颜色，不用二次理解：
//   <0.2 无 → 灰；0.2-0.4 → 淡黄；0.4-1.0 → 橙；1.0-2.0 → 绯红
const LEVELS = [
  { value: 0, label: '没烧', desc: '基本无霞', color: '#c9cfd7', soft: '#f4f6f8' },
  { value: 1, label: '一般', desc: '有淡霞', color: '#ffe9a8', soft: '#fffbf0' },
  { value: 2, label: '很好', desc: '成片橙红', color: '#ff9e3d', soft: '#fff5ea' },
  { value: 3, label: '大烧', desc: '满天红透', color: '#e4322f', soft: '#fdf1f0' },
];

// 打卡可提交的时间窗（北京时间，小时，闭区间）。
// 全国日照时差最大约 2 小时，取宽窗避免漏掉西部/东部用户。
const REPORT_WINDOWS = {
  dawn: [4.5, 9.5],   // 04:30 - 09:30
  dusk: [16.5, 21.5], // 16:30 - 21:30
};

// 广告位 ID：流量主开通后填这里，留空则不渲染广告
const AD_UNIT_ID = '';

// 本地演示清单（结构与云端 latest.json 完全一致，方便日后切换）
// url = 1080（未登录浏览）；hd = 4000（登录后浏览 / 查看原图）；save = 保存到相册（4000）
const MOCK_MANIFEST = {
  updated: '2026-11-13 15:52',
  cycle: '06Z',
  next: '21:00',
  date: '2026-11-13',
  _mock: true,
  // 演示阶段说明：本地包放不下 6 张 4000（单张 457 KB，6 张 2.7 MB > 2 MB 上限），
  // 所以只给「今晚 / 明晚」两帧配了真实 4000（*_4k.webp），其余四帧 hd 回退 1080。
  // 云端上线后 6 帧全部给 4000，代码不用改（hd 缺省会回退 url）。
  frames: [
    { key: 't_dawn', eventTime: '06:32', url: '/assets/demo/t_dawn.webp', hd: '/assets/demo/t_dawn.webp', save: '/assets/demo/t_dawn.webp' },
    { key: 't_dusk', eventTime: '17:01', url: '/assets/demo/t_dusk.webp', hd: '/assets/demo/t_dusk_4k.webp', save: '/assets/demo/t_dusk_4k.webp' },
    { key: 'm_dawn', eventTime: '06:33', url: '/assets/demo/m_dawn.webp', hd: '/assets/demo/m_dawn.webp', save: '/assets/demo/m_dawn.webp' },
    { key: 'm_dusk', eventTime: '17:00', url: '/assets/demo/m_dusk.webp', hd: '/assets/demo/m_dusk_4k.webp', save: '/assets/demo/m_dusk_4k.webp' },
    { key: 'd2_dawn', eventTime: '06:33', url: '/assets/demo/d2_dawn.webp', hd: '/assets/demo/d2_dawn.webp', save: '/assets/demo/d2_dawn.webp' },
    { key: 'd2_dusk', eventTime: '17:00', url: '/assets/demo/d2_dusk.webp', hd: '/assets/demo/d2_dusk.webp', save: '/assets/demo/d2_dusk.webp' },
  ],
};

module.exports = {
  CLOUD_ENV,
  USE_MOCK,
  FRAMES,
  LEVELS,
  AD_UNIT_ID,
  REPORT_WINDOWS,
  MOCK_MANIFEST,
};
