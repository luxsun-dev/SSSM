// 統合後の web/app.js から進捗制御・経過時間フォーマット関数を抽出し、決定論的モックで検証する
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const source = fs.readFileSync('web/app.js', 'utf8');
const startIdx = source.indexOf('function setBusy(value)');
const endIdx = source.indexOf('// 主要操作ハンドラ');
assert.ok(startIdx >= 0 && endIdx > startIdx, 'web/app.js から進捗制御ブロックを抽出できること');
const controller = source.slice(startIdx, endIdx);

async function scenario(name, statuses, { throwBridge = false, slowClock = false } = {}) {
  const elements = new Map();
  const toasts = [];
  const frames = [];
  const delays = [];
  let begins = 0;
  let now = 0;

  function $(key) {
    if (!elements.has(key)) {
      const classes = new Set(['hidden']);
      elements.set(key, {
        textContent: '',
        style: {},
        disabled: false,
        classList: {
          add: k => classes.add(k),
          remove: k => classes.delete(k),
          contains: k => classes.has(k),
          toggle: (k, v) => (v ? classes.add(k) : classes.delete(k)),
        },
      });
    }
    return elements.get(key);
  }

  const buttons = [{ disabled: false }];
  const context = {
    $,
    $$: () => buttons,
    jobPromise: null,
    jobRevision: -1,
    metadataQueued: false,
    pendingLibrarySync: false,
    handleLibraryChangedEvent: async () => {},
    state: { language: 'ja' },
    names: { ja: '日本語' },
    t: (key, args = {}) => key + JSON.stringify(args),
    applySnapshot: () => {},
    renderCache: () => {},
    refreshMetadata: async () => {},
    toast: (...args) => toasts.push(args),
    Date: { now: () => now },
    sleepUi: async ms => {
      delays.push(ms);
      frames.push({
        label: $('#progress-label').textContent,
        note: $('#progress-note').textContent,
        eta: $('#progress-eta').textContent,
      });
      now += slowClock ? 100000 : ms;
    },
    bridge: async method => {
      if (method === 'begin_operation') {
        begins++;
        return { ok: true };
      }
      if (method === 'get_initial_state') return { cache: {} };
      if (method === 'cancel_refresh') return { ok: true };
      if (throwBridge) throw new Error('test bridge failure');
      assert.ok(statuses.length, '不要なポーリングが発生しないこと');
      return { status: statuses.shift(), revision: 1 };
    },
  };

  vm.createContext(context);
  vm.runInContext(controller, context);
  await Promise.all([context.runJob('metadata'), context.runJob('metadata')]);

  assert.equal(begins, 1, '重複ジョブの起動を抑止すること');
  assert.equal($('#progress').classList.contains('hidden'), true, '終了後に進捗カードが閉じること');
  assert.equal(buttons[0].disabled, false, '操作ボタンの無効状態が解除されること');
  assert.ok(delays.includes(1500), '完了表示の待機時間があること');
  assert.equal(context.jobPromise, null, 'ジョブ参照が解放されること');
  console.log('PASS ' + name);
  return frames;
}

// 旧 rc7_duration.cjs 相当の全9言語 formatDuration 検証
function verifyFormatDurationAllLocales() {
  const fnStart = source.indexOf('function formatDuration(value)');
  const fnEnd = source.indexOf('function showProgress(s)');
  assert.ok(fnStart >= 0 && fnEnd > fnStart, 'formatDuration 関数を抽出できること');
  const fnCode = source.slice(fnStart, fnEnd);
  const cases = [5, 59, 60, 65, 119, 120, 125, 359, 360, 365];
  const languages = ['en', 'ja', 'zh-CN', 'zh-TW', 'ru', 'es', 'pt-BR', 'de', 'ko'];

  for (const language of languages) {
    const strings = JSON.parse(fs.readFileSync(`locales/${language}.json`, 'utf8'));
    const context = {
      t: (key, args = {}) => strings[key].replace(/\{(\w+)\}/g, (_, k) => args[k]),
    };
    vm.createContext(context);
    vm.runInContext(fnCode, context);

    for (const seconds of cases) {
      const formatted = context.formatDuration(seconds);
      if (seconds >= 60) assert.ok(formatted.includes(String(Math.floor(seconds / 60))), `${language} ${seconds}s 分表記`);
      if (seconds % 60) assert.ok(formatted.includes(String(seconds % 60)), `${language} ${seconds}s 秒表記`);
      if (language === 'ja') {
        const expected = (seconds >= 60 ? `${Math.floor(seconds / 60)}分` : '') + (seconds % 60 ? `${seconds % 60}秒` : '');
        assert.equal(formatted, expected);
      }
    }
  }
  console.log('PASS formatDuration all 9 locales');
}

const done = (extra = {}) => ({
  running: false,
  phase: 'metadata',
  operation: 'metadata',
  total: 113,
  completed: 113,
  percent: 100,
  success: 113,
  failed: 0,
  cached: 0,
  fallback: 0,
  ...extra,
});

(async () => {
  verifyFormatDurationAllLocales();
  await scenario('all success', [done()]);
  await scenario('A: 112 success + 1 placeholder', [done({ success: 112, fallback: 1 })]);
  const waiting = { ...done(), running: true, phase: 'rate_limited', completed: 87, success: 87, percent: 77, wait_seconds: 14 };
  const frames = await scenario('B: rate limit > watchdog interval resumes and completes', [waiting, { ...waiting, wait_seconds: 1 }, done()], { slowClock: true });
  assert.ok(frames.some(f => f.note.startsWith('rate_limit_body') && f.eta.includes('14')));
  assert.ok(!frames.some(f => f.label.startsWith('offline')));
  await scenario('offline fallback', [done({ success: 0, failed: 26, cached: 87, offline: true })]);
  await scenario('user cancel', [done({ cancelled: true, completed: 87 })]);
  await scenario('fatal worker error', [done({ error: 'OSError' })]);
  await scenario('bridge failure', [], { throwBridge: true });
  await scenario('bounded retries exhausted', [done({ issue: 'rate_limited', success: 87, failed: 26 })]);
})().catch(e => {
  console.error(e);
  process.exitCode = 1;
});
