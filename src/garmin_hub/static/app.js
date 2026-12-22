/* Alpine.js state + Chart.js renderer for garmin-hub (100% local, zero external CDNs). */

const _charts = { mobile: null, desktop: null };

const goalLinePlugin = {
  id: 'goalLine',
  afterDatasetsDraw(chart, _args, pluginOptions) {
    const goal = pluginOptions && pluginOptions.value;
    if (goal === null || goal === undefined) return;
    const yScale = chart.scales.y;
    const area = chart.chartArea;
    if (!yScale || !area) return;
    const y = yScale.getPixelForValue(goal);
    if (y < area.top || y > area.bottom) return;
    const ctx = chart.ctx;
    ctx.save();
    ctx.setLineDash([5, 5]);
    ctx.strokeStyle = pluginOptions.color || 'rgba(182, 189, 208, 0.7)';
    ctx.lineWidth = 1.25;
    ctx.beginPath();
    ctx.moveTo(area.left, y);
    ctx.lineTo(area.right, y);
    ctx.stroke();
    ctx.restore();
  },
};

if (window.Chart) {
  window.Chart.register(goalLinePlugin);
}

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function hexToRgba(color, alpha) {
  if (!color || !color.startsWith('#')) return color;
  let hex = color.slice(1);
  if (hex.length === 3) hex = hex.split('').map((c) => c + c).join('');
  const r = parseInt(hex.slice(0, 2), 16);
  const g = parseInt(hex.slice(2, 4), 16);
  const b = parseInt(hex.slice(4, 6), 16);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

const CORE_METRIC_KEYS = [
  'steps',
  'resting_hr',
  'body_battery_high',
  'body_battery_latest',
  'sleep_seconds',
  'hrv_last_night',
  'stress_avg',
  'active_kcal',
  'floors_ascended',
  'intensity_moderate_min',
  'intensity_vigorous_min',
];

function hasCoreMetrics(row) {
  return CORE_METRIC_KEYS.some((key) => row && row[key] !== null && row[key] !== undefined);
}

function safeStorageGet(key) {
  try {
    return localStorage.getItem(key);
  } catch (_err) {
    return null;
  }
}

function safeStorageSet(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch (_err) {
    // Ignore storage errors (e.g., Safari Private Mode)
  }
}

function localTodayIso() {
  const now = new Date();
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, '0');
  const d = String(now.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function buildDateRange(endIso, days) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(endIso || ''));
  const baseMs = match
    ? Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]))
    : (() => {
        const now = new Date();
        return Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
      })();
  const count = Math.max(1, Number(days) || 7);
  const out = [];
  for (let i = count - 1; i >= 0; i -= 1) {
    const dt = new Date(baseMs - i * 86400000);
    const y = dt.getUTCFullYear();
    const m = String(dt.getUTCMonth() + 1).padStart(2, '0');
    const d = String(dt.getUTCDate()).padStart(2, '0');
    out.push(`${y}-${m}-${d}`);
  }
  return out;
}

function garminHub() {
  return {
    loading: true,
    loadError: '',
    trendsError: '',
    darkMode: true,
    tab: 'today',
    metric: 'steps',
    range: '7d',
    ranges: ['7d', '30d', '90d'],
    aiExpanded: false,
    signalsExpanded: false,
    insightSection: 'vitals',
    showAllVitals: false,
    briefDetailsOpen: false,
    briefHistoryOpen: false,
    expandedBriefId: null,
    nowTick: Date.now(),
    snapshot: { meta: {}, today: {}, baselines: {}, series: {}, recent_activities: [], insights: {}, llm_brief: null },
    insights: {},
    meta: { stale: false, stale_hours: null, last_error: null, api_key_warning: false, api_key_days_left: null, api_key_expires_at: null },
    today: {},
    trendsCache: {},
    activities: [],
    activityRange: '90d',
    activityRanges: ['7d', '30d', '90d', 'all'],
    activitiesCache: {},
    activityTypes: ['All'],
    activityFilter: 'All',
    expandedActivityId: null,
    briefs: [],
    dailyRings: [],
    trendPills: [],
    spotlight: {
      title: 'Steps',
      latest: '—',
      badge: '',
      badgeColor: 'var(--text-muted)',
      hasData: false,
      emptyMessage: 'No readings yet for this range.',
      stats: [],
      stages: [],
      factors: [],
      note: '',
    },

    async init() {
      const savedTheme = safeStorageGet('garmin_hub_theme');
      if (savedTheme === 'light') this.darkMode = false;
      document.documentElement.classList.toggle('theme-light', !this.darkMode);
      document.body.classList.toggle('theme-light', !this.darkMode);
      this._lastIsDesktop = window.innerWidth >= 1024;
      this._lastRefreshAt = 0;

      window.addEventListener('resize', () => {
        clearTimeout(this._resizeTimer);
        this._resizeTimer = setTimeout(() => {
          const isDesktop = window.innerWidth >= 1024;
          if (isDesktop !== this._lastIsDesktop) {
            this._lastIsDesktop = isDesktop;
            this.drawSpotlight(false);
          }
        }, 120);
      });

      this._tickTimer = setInterval(() => {
        this.nowTick = Date.now();
      }, 60000);

      this._refreshTimer = setInterval(() => {
        if (!document.hidden) {
          this.refreshData();
        }
      }, 300000);

      document.addEventListener('visibilitychange', () => {
        if (!document.hidden && Date.now() - this._lastRefreshAt >= 300000) {
          this.refreshData();
        }
      });

      try {
        const snapResp = await fetch('/garmin.json', { cache: 'no-store' });
        if (!snapResp.ok) throw new Error(`HTTP ${snapResp.status}`);
        this.snapshot = await snapResp.json();
        this.meta = this.snapshot.meta || {};
        this.today = this.snapshot.today || {};
        this.insights = this.snapshot.insights || {};
        this.signalsExpanded = Boolean(
          this.insights.health_signals && this.insights.health_signals.anomaly_count >= 2
        );
        this.insightSection = (
          this.insights.health_signals && this.insights.health_signals.anomaly_count > 0
        ) ? 'vitals' : 'sleep';
        this.nowTick = Date.now();
        this._lastRefreshAt = this.nowTick;
        await this.ensureTrends(7);
        this.rebuildCards();
        this.updateSpotlightState();
      } catch (err) {
        this.loadError = `Failed to load dashboard data: ${err.message}`;
      } finally {
        this.loading = false;
        this.$nextTick(() => this.drawSpotlight());
      }
    },

    async refreshData() {
      try {
        const snapResp = await fetch('/garmin.json', { cache: 'no-store' });
        if (!snapResp.ok) return;
        this.snapshot = await snapResp.json();
        this.meta = this.snapshot.meta || {};
        this.today = this.snapshot.today || {};
        this.insights = this.snapshot.insights || {};
        if (this.insights.health_signals && this.insights.health_signals.anomaly_count >= 2) {
          this.signalsExpanded = true;
        }
        this.nowTick = Date.now();
        this._lastRefreshAt = this.nowTick;
        this.trendsCache = {};
        this.activitiesCache = {};
        await this.ensureTrends(parseInt(this.range, 10));
        this.rebuildCards();
        this.updateSpotlightState();
        if (this.tab === 'today') {
          this.$nextTick(() => this.drawSpotlight(false));
        } else if (this.tab === 'activities') {
          await this.loadActivities(true);
        }
      } catch (_err) {
        // Ignore transient background refresh errors
      }
    },

    toggleTheme() {
      this.darkMode = !this.darkMode;
      safeStorageSet('garmin_hub_theme', this.darkMode ? 'dark' : 'light');
      document.documentElement.classList.toggle('theme-light', !this.darkMode);
      document.body.classList.toggle('theme-light', !this.darkMode);
      this.$nextTick(() => this.drawSpotlight(false));
    },

    async setTab(nextTab) {
      this.tab = nextTab;
      if (nextTab === 'activities' && this.activities.length === 0) {
        await this.loadActivities();
      } else if (nextTab === 'insights' && this.briefs.length === 0) {
        await this.loadBriefs();
      } else if (nextTab === 'today') {
        this.$nextTick(() => this.drawSpotlight(false));
      }
      window.scrollTo({ top: 0, behavior: 'smooth' });
    },

    async selectMetric(id, scrollToChart) {
      this.metric = id;
      if ((id === 'weight' || id === 'vo2') && this.range === '7d') {
        const currentVals = this.buildMetricConfig().values || [];
        const hasIn7d = currentVals.some((v) => v !== null && v !== undefined);
        if (!hasIn7d) {
          await this.ensureTrends(30);
          const prevRange = this.range;
          this.range = '30d';
          const hasIn30d = (this.buildMetricConfig().values || []).some((v) => v !== null && v !== undefined);
          if (!hasIn30d) {
            this.range = prevRange;
          }
        }
      }
      this.updateSpotlightState();
      this.$nextTick(() => {
        this.drawSpotlight();
        if (scrollToChart) {
          const target = ['spotlight-mobile', 'spotlight-desktop']
            .map((elId) => document.getElementById(elId))
            .find((el) => el && el.offsetParent !== null);
          if (target) target.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        }
      });
    },

    async setRange(nextRange) {
      this.range = nextRange;
      const days = parseInt(nextRange, 10);
      await this.ensureTrends(days);
      this.updateSpotlightState();
      this.$nextTick(() => this.drawSpotlight());
    },

    async ensureTrends(days) {
      if (this.trendsCache[days]) {
        this.trendsError = '';
        return this.trendsCache[days];
      }
      try {
        const resp = await fetch(`/api/trends?days=${days}`, { cache: 'no-store' });
        if (!resp.ok) {
          this.trendsError = `Failed to load ${days}d trends (HTTP ${resp.status}).`;
          return null;
        }
        this.trendsCache[days] = await resp.json();
        this.trendsError = '';
        return this.trendsCache[days];
      } catch (err) {
        this.trendsError = `Failed to load ${days}d trends: ${err.message}`;
        return null;
      }
    },

    async loadActivities(force = false) {
      const key = this.activityRange;
      if (!force && this.activitiesCache[key]) {
        this._applyActivities(this.activitiesCache[key]);
        return;
      }
      const isAll = key === 'all';
      const days = isAll ? 365 : parseInt(key, 10);
      const limit = isAll ? 100 : 50;
      try {
        const resp = await fetch(`/api/activities?days=${days}&limit=${limit}`, { cache: 'no-store' });
        if (!resp.ok) return;
        const data = await resp.json();
        const items = data.activities || [];
        this.activitiesCache[key] = items;
        this._applyActivities(items);
      } catch (_err) {
        // Non-fatal UI fetch error
      }
    },

    _applyActivities(items) {
      this.activities = items;
      const types = new Set(['All']);
      for (const a of this.activities) {
        if (a.activity_type) types.add(a.activity_type);
      }
      this.activityTypes = Array.from(types);
      if (!this.activityTypes.includes(this.activityFilter)) {
        this.activityFilter = 'All';
      }
    },

    async setActivityRange(nextRange) {
      this.activityRange = nextRange;
      await this.loadActivities();
    },

    activitiesSubtitle() {
      const label = this.activityRange === 'all' ? 'All (365d)' : `Last ${this.activityRange}`;
      const list = this.filteredActivities();
      const count = list.length;
      const noun = count === 1 ? 'activity' : 'activities';
      let line = `${label} · ${count} ${noun}`;
      const dates = list.map((a) => a.date_iso).filter(Boolean).sort();
      if (dates.length > 0) {
        const oldest = dates[0];
        const newest = dates[dates.length - 1];
        line += oldest === newest ? ` · ${oldest}` : ` · ${oldest} – ${newest}`;
      }
      return line;
    },

    async loadBriefs() {
      try {
        const resp = await fetch('/api/briefs?limit=14', { cache: 'no-store' });
        if (!resp.ok) return;
        const data = await resp.json();
        this.briefs = data.briefs || [];
      } catch (_err) {
        // Non-fatal UI fetch error
      }
    },

    filteredActivities() {
      if (this.activityFilter === 'All') return this.activities;
      return this.activities.filter((a) => a.activity_type === this.activityFilter);
    },

    toggleActivity(id) {
      this.expandedActivityId = this.expandedActivityId === id ? null : id;
    },

    isRunning(a) {
      return typeof a.activity_type === 'string' && a.activity_type.toLowerCase().includes('run');
    },

    hasPauseTime(a) {
      return a.moving_duration_s !== null && a.moving_duration_s !== undefined
        && a.moving_ratio !== null && a.moving_ratio !== undefined && a.moving_ratio < 0.9;
    },

    fmtMovingTotal(a) {
      if (this.hasPauseTime(a)) {
        const total = a.elapsed_duration_s || a.duration_s;
        return `${this.fmtDuration(a.moving_duration_s)} / ${this.fmtDuration(total)}`;
      }
      return this.fmtDuration(a.moving_duration_s || a.duration_s);
    },

    fmtSpeedOrPace(a) {
      if (this.isRunning(a) && a.avg_pace_sec_per_km) {
        const mins = Math.floor(a.avg_pace_sec_per_km / 60);
        const secs = String(a.avg_pace_sec_per_km % 60).padStart(2, '0');
        return `${mins}:${secs} /km`;
      }
      if (a.avg_speed_kmh !== null && a.avg_speed_kmh !== undefined) {
        return `${Number(a.avg_speed_kmh).toFixed(1)} km/h`;
      }
      return '—';
    },

    zoneColor(zone) {
      const map = { 1: 'var(--z1)', 2: 'var(--z2)', 3: 'var(--z3)', 4: 'var(--z4)', 5: 'var(--z5)' };
      return map[zone] || 'var(--z1)';
    },

    fmtEnergyDrain(val) {
      if (val === null || val === undefined || Number.isNaN(Number(val))) return '—';
      const n = Math.round(Number(val));
      if (n < 0) return `−${Math.abs(n)} pts`;
      if (n > 0) return `+${n} pts`;
      return '0 pts';
    },

    fmtElevation(gain, loss) {
      const hasGain = gain !== null && gain !== undefined;
      const hasLoss = loss !== null && loss !== undefined;
      if (!hasGain && !hasLoss) return '—';
      return `+${hasGain ? Math.round(gain) : 0} / −${hasLoss ? Math.round(loss) : 0} m`;
    },

    fmtLoadEffect(a) {
      const load = a.training_load !== null && a.training_load !== undefined ? Math.round(Number(a.training_load)) : null;
      if (load === null && !a.training_effect_label) return '—';
      if (load !== null && a.training_effect_label) return `${load} · ${a.training_effect_label}`;
      return load !== null ? String(load) : a.training_effect_label;
    },

    fmtCadenceStride(a) {
      const parts = [];
      if (a.cadence_spm) parts.push(`${a.cadence_spm} spm`);
      if (a.stride_length_cm) parts.push(`${a.stride_length_cm} cm`);
      return parts.length ? parts.join(' · ') : '—';
    },

    headerSubtitle() {
      const d = this.today.date_iso;
      return d ? `Latest · ${d}` : 'Personal API';
    },

    freshnessText() {
      if (this.meta.stale) {
        return this.meta.stale_hours !== null ? `Stale · ${Math.round(this.meta.stale_hours)}h` : 'No sync';
      }
      if (!this.meta.last_sync_ok_at) return 'Ready';
      const mins = Math.max(0, Math.round((this.nowTick - Date.parse(this.meta.last_sync_ok_at)) / 60000));
      if (mins < 1) return 'Just now';
      if (mins < 60) return `${mins}m ago`;
      return `${Math.round(mins / 60)}h ago`;
    },

    bodyBatteryPct() {
      const val = Number(this.today.body_battery_latest);
      return Number.isFinite(val) ? Math.max(0, Math.min(1, val / 100)) : 0;
    },

    bodyBatterySubline() {
      const ch = this.today.body_battery_charged;
      const dr = this.today.body_battery_drained;
      const stress = this.today.stress_avg;
      const parts = [];
      if (ch !== null && ch !== undefined) parts.push(`+${ch}`);
      if (dr !== null && dr !== undefined) parts.push(`−${Math.abs(dr)}`);
      let line = parts.length ? `${parts.join(' / ')} today` : 'No charge data';
      if (stress !== null && stress !== undefined) line += ` · Stress ${stress}`;
      return line;
    },

    ringDash(pct, r) {
      const c = 2 * Math.PI * r;
      const clamped = Math.max(0.03, Math.min(1, Number(pct) || 0));
      return `${(c * clamped).toFixed(1)} ${c.toFixed(1)}`;
    },

    rebuildCards() {
      const t = this.today || {};
      const b = this.snapshot.baselines || {};
      const steps = t.steps ?? 0;
      const stepGoal = t.step_goal || 10000;
      const sleepSec = t.sleep_seconds;
      const sleepScore = t.sleep_score;
      const activeMin = t.active_minutes;
      const activeGoal = Math.max(15, Math.round((t.intensity_goal_min || 150) / 7));
      const floors = t.floors_ascended;
      const ready = t.readiness || {};
      const rhr = t.resting_hr;

      this.dailyRings = [
        {
          id: 'steps',
          label: 'Steps',
          sub: `${this.fmtK(stepGoal)} goal`,
          center: t.steps !== null && t.steps !== undefined ? this.fmtK(steps) : '—',
          pct: stepGoal > 0 ? steps / stepGoal : 0,
          color: 'var(--c-steps)',
        },
        {
          id: 'sleep',
          label: 'Sleep',
          sub: sleepSec ? this.fmtDuration(sleepSec) : 'No data',
          center: sleepScore !== null && sleepScore !== undefined ? String(sleepScore) : '—',
          pct: sleepScore !== null && sleepScore !== undefined ? sleepScore / 100 : (sleepSec ? sleepSec / 28800 : 0),
          color: 'var(--c-sleep)',
        },
        {
          id: 'active',
          label: 'Active',
          sub: `${activeGoal}m goal`,
          center: activeMin !== null && activeMin !== undefined ? `${activeMin}m` : '—',
          pct: activeMin !== null && activeMin !== undefined ? activeMin / activeGoal : 0,
          color: 'var(--c-active)',
        },
        {
          id: 'floors',
          label: 'Floors',
          sub: `${t.floors_goal || 10} goal`,
          center: floors !== null && floors !== undefined ? String(Math.round(floors)) : '—',
          pct: floors !== null && floors !== undefined ? floors / (t.floors_goal || 10) : 0,
          color: 'var(--c-floors)',
        },
        {
          id: 'readiness',
          label: 'Ready',
          sub: 'est./100',
          center: ready.score !== null && ready.score !== undefined ? String(ready.score) : '—',
          pct: ready.score !== null && ready.score !== undefined ? ready.score / 100 : 0,
          color: 'var(--c-ready)',
        },
        {
          id: 'rhr',
          label: 'Rest HR',
          sub: 'bpm',
          center: rhr !== null && rhr !== undefined ? String(rhr) : '—',
          pct: rhr ? Math.max(0.2, Math.min(1, (90 - rhr) / 50)) : 0,
          color: 'var(--c-rhr)',
        },
      ];

      const w = t.weight;
      const vo2 = t.vo2_max;
      const acwr = t.acwr || {};
      const hrvDelta = b.hrv_delta_pct;

      this.trendPills = [
        {
          id: 'weight',
          label: 'Weight',
          value: w ? `${w.value.toFixed(1)} kg` : '—',
          delta: w && w.delta_30d !== null ? `${w.delta_30d > 0 ? '+' : ''}${w.delta_30d.toFixed(1)} kg · 30d` : (w ? `${w.days_ago}d ago` : 'No readings'),
          tone: w && w.delta_30d !== null && w.delta_30d <= 0 ? 'var(--success)' : 'var(--text-muted)',
          color: 'var(--c-weight)',
        },
        {
          id: 'vo2',
          label: 'VO2 max',
          value: vo2 && vo2.value !== null ? vo2.value.toFixed(1) : '—',
          delta: vo2 && vo2.recorded_date ? `${vo2.days_ago}d ago${vo2.fitness_age ? ' · Age ' + Math.round(vo2.fitness_age) : ''}` : 'No readings',
          tone: 'var(--text-muted)',
          color: 'var(--c-vo2)',
        },
        {
          id: 'hrv',
          label: 'HRV',
          value: t.hrv_last_night !== null && t.hrv_last_night !== undefined ? `${Math.round(t.hrv_last_night)} ms` : '—',
          delta: hrvDelta !== null && hrvDelta !== undefined ? `${hrvDelta > 0 ? '+' : ''}${hrvDelta.toFixed(1)}% vs 28d` : (t.hrv_status || '—'),
          tone: hrvDelta !== null && hrvDelta >= 0 ? 'var(--success)' : (hrvDelta !== null ? 'var(--warning)' : 'var(--text-muted)'),
          color: 'var(--c-hrv)',
        },
        {
          id: 'load',
          label: 'Load Ratio',
          value: acwr.ratio !== null && acwr.ratio !== undefined ? acwr.ratio.toFixed(2) : '—',
          delta: this.formatAcwrStatus(acwr.status),
          tone: acwr.status === 'optimal' ? 'var(--success)' : (acwr.status === 'elevated' || acwr.status === 'high' ? 'var(--warning)' : 'var(--text-muted)'),
          color: 'var(--c-load)',
        },
      ];
    },

    buildMetricConfig() {
      const days = parseInt(this.range, 10);
      const trend = this.trendsCache[days] || { daily: [], vo2_max: [], baselines: this.snapshot.baselines || {} };
      const allDaily = trend.daily || [];
      const b = trend.baselines || this.snapshot.baselines || {};
      const t = this.today || {};
      const med28 = b.medians_28d || {};

      const weightRows = allDaily.filter((r) => r.weight_kg !== null && r.weight_kg !== undefined);
      const coreDaily = allDaily.filter(hasCoreMetrics);
      const byDate = new Map(coreDaily.map((r) => [r.date_iso, r]));
      const lastCoreDate = coreDaily.length > 0 ? coreDaily[coreDaily.length - 1].date_iso : null;
      const endIso = [t.date_iso, lastCoreDate].filter(Boolean).sort().pop() || localTodayIso();
      const dateRange = buildDateRange(endIso, days);
      const labels = dateRange.map((d) => d.slice(5));

      const makeSeries = (fn) => dateRange.map((d) => (byDate.has(d) ? fn(byDate.get(d)) : null));

      switch (this.metric) {
        case 'body_battery':
          return {
            title: 'Body battery',
            latest: this.fmtInt(t.body_battery_latest),
            badge: `Peak ${this.fmtInt(t.body_battery_high)} · low ${this.fmtInt(t.body_battery_low)}`,
            badgeColor: 'var(--c-bb)',
            type: 'line',
            colorVar: '--c-bb',
            labels,
            values: makeSeries((r) => r.body_battery_high),
            stats: [
              { label: 'Charged', value: t.body_battery_charged !== null && t.body_battery_charged !== undefined ? `+${t.body_battery_charged}` : '—' },
              { label: 'Drained', value: t.body_battery_drained !== null && t.body_battery_drained !== undefined ? `−${Math.abs(t.body_battery_drained)}` : '—' },
              { label: 'Stress avg', value: this.fmtInt(t.stress_avg) },
              { label: '28d peak', value: med28.body_battery_high !== null && med28.body_battery_high !== undefined ? String(Math.round(med28.body_battery_high)) : '—' },
            ],
            stages: [],
            factors: [],
            note: 'Daily peak Body Battery over the selected window.',
          };
        case 'sleep': {
          const stageDefs = [
            ['Deep', t.deep_sleep_seconds || 0, 'var(--c-sleep)'],
            ['Light', t.light_sleep_seconds || 0, 'var(--c-steps)'],
            ['REM', t.rem_sleep_seconds || 0, 'var(--c-floors)'],
            ['Awake', t.awake_sleep_seconds || 0, 'var(--warning)'],
          ].filter(([, sec]) => sec > 0);
          const total = stageDefs.reduce((acc, [, sec]) => acc + sec, 0);
          const stages = total > 0
            ? stageDefs.map(([label, sec, color]) => ({
                label,
                pct: Math.max(1, Math.round((sec / total) * 100)),
                text: this.fmtDuration(sec),
                color,
              }))
            : [];
          return {
            title: 'Sleep',
            latest: this.fmtDuration(t.sleep_seconds),
            badge: t.sleep_score !== null && t.sleep_score !== undefined ? `Score ${t.sleep_score}` : '',
            badgeColor: 'var(--c-sleep)',
            type: 'line',
            colorVar: '--c-sleep',
            labels,
            values: makeSeries((r) => (r.sleep_seconds !== null && r.sleep_seconds !== undefined ? Number((r.sleep_seconds / 3600).toFixed(2)) : null)),
            stats: [
              { label: 'Deep', value: this.fmtDuration(t.deep_sleep_seconds) },
              { label: 'REM', value: this.fmtDuration(t.rem_sleep_seconds) },
              { label: 'Delta 28d', value: b.sleep_delta_min !== null && b.sleep_delta_min !== undefined ? `${b.sleep_delta_min > 0 ? '+' : ''}${b.sleep_delta_min}m` : '—' },
              { label: 'Regularity', value: b.sleep_regularity_std_min !== null && b.sleep_regularity_std_min !== undefined ? `σ ${b.sleep_regularity_std_min}m` : '—' },
            ],
            stages,
            factors: [],
            note: 'Hours slept per night plus 14-day bedtime regularity (σ around midnight).',
          };
        }
        case 'active': {
          const goal = Math.max(15, Math.round((t.intensity_goal_min || 150) / 7));
          return {
            title: 'Active Minutes',
            latest: t.active_minutes !== null && t.active_minutes !== undefined ? `${t.active_minutes} min` : '—',
            badge: `Goal ${goal}m / day`,
            badgeColor: 'var(--c-active)',
            type: 'bar',
            goal,
            colorVar: '--c-active',
            labels,
            values: makeSeries((r) => r.active_minutes),
            stats: [
              { label: 'Moderate', value: t.intensity_moderate_min !== null && t.intensity_moderate_min !== undefined ? `${t.intensity_moderate_min}m` : '—' },
              { label: 'Vigorous', value: t.intensity_vigorous_min !== null && t.intensity_vigorous_min !== undefined ? `${t.intensity_vigorous_min}m (×2)` : '—' },
              { label: 'Weekly goal', value: `${t.intensity_goal_min || 150}m` },
              { label: 'Active kcal', value: this.fmtInt(t.active_kcal) },
            ],
            stages: [],
            factors: [],
            note: 'Garmin intensity minutes = moderate + 2 × vigorous. Run sync/backfill to populate history.',
          };
        }
        case 'floors': {
          const flGoal = t.floors_goal || 10;
          return {
            title: 'Floors Climbed',
            latest: this.fmtInt(t.floors_ascended),
            badge: `Goal ${flGoal}`,
            badgeColor: 'var(--c-floors)',
            type: 'bar',
            goal: flGoal,
            colorVar: '--c-floors',
            labels,
            values: makeSeries((r) => r.floors_ascended),
            stats: [
              { label: 'Ascended', value: this.fmtInt(t.floors_ascended) },
              { label: 'Descended', value: this.fmtInt(t.floors_descended) },
              { label: 'Goal', value: String(flGoal) },
              { label: 'Elev. est.', value: t.floors_ascended !== null && t.floors_ascended !== undefined ? `${Math.round(t.floors_ascended * 3)} m` : '—' },
            ],
            stages: [],
            factors: [],
            note: 'Floors climbed vs Garmin daily floors goal.',
          };
        }
        case 'readiness': {
          const r = t.readiness || {};
          const fColors = ['var(--c-sleep)', 'var(--c-hrv)', 'var(--c-rhr)', 'var(--c-bb)', 'var(--c-ready)'];
          return {
            title: 'Readiness (est.)',
            latest: r.score !== null && r.score !== undefined ? `${r.score} / 100` : '—',
            badge: r.label || 'Proxy estimate',
            badgeColor: r.score === null || r.score === undefined
              ? 'var(--text-muted)'
              : (r.score >= 80 ? 'var(--success)' : (r.score >= 60 ? 'var(--warning)' : 'var(--error)')),
            type: 'line',
            colorVar: '--c-ready',
            labels,
            values: makeSeries((row) => row.readiness_est),
            stats: [
              { label: 'Sleep 28d', value: med28.sleep_seconds ? this.fmtDuration(med28.sleep_seconds) : '—' },
              { label: 'HRV 28d', value: med28.hrv_last_night ? `${Math.round(med28.hrv_last_night)} ms` : '—' },
              { label: 'RHR 28d', value: med28.resting_hr ? `${Math.round(med28.resting_hr)} bpm` : '—' },
              { label: 'Stress', value: this.fmtInt(t.stress_avg) },
            ],
            stages: [],
            factors: (r.factors || []).map((f, idx) => ({ ...f, color: fColors[idx % fColors.length] })),
            note: 'Transparent local estimate (not official Garmin Training Readiness); weights re-normalize when fields are missing.',
          };
        }
        case 'rhr':
          return {
            title: 'Resting HR',
            latest: t.resting_hr !== null && t.resting_hr !== undefined ? `${t.resting_hr} bpm` : '—',
            badge: b.rhr_delta !== null && b.rhr_delta !== undefined ? `${b.rhr_delta > 0 ? '+' : ''}${b.rhr_delta} vs 28d` : '',
            badgeColor: b.rhr_delta !== null && b.rhr_delta <= 0 ? 'var(--success)' : 'var(--warning)',
            type: 'line',
            colorVar: '--c-rhr',
            labels,
            values: makeSeries((r) => r.resting_hr),
            stats: [
              { label: '28d median', value: med28.resting_hr ? `${med28.resting_hr} bpm` : '—' },
              { label: 'Min today', value: t.min_hr ? `${t.min_hr} bpm` : '—' },
              { label: 'Max today', value: t.max_hr ? `${t.max_hr} bpm` : '—' },
              { label: 'SpO2 avg', value: t.spo2_avg ? `${Number(t.spo2_avg).toFixed(1)}%` : '—' },
            ],
            stages: [],
            factors: [],
            note: 'Lower resting heart rate vs your 28-day median generally reflects better recovery.',
          };
        case 'weight': {
          const w = t.weight || {};
          return {
            title: 'Weight',
            latest: t.weight ? `${w.value.toFixed(1)} kg` : '—',
            badge: w.goal_kg ? `Goal ${w.goal_kg.toFixed(1)} kg` : (w.delta_30d !== null && w.delta_30d !== undefined ? `${w.delta_30d > 0 ? '+' : ''}${w.delta_30d.toFixed(1)} kg · 30d` : ''),
            badgeColor: 'var(--c-weight)',
            type: 'line',
            goal: w.goal_kg || null,
            colorVar: '--c-weight',
            sparse: true,
            labels: weightRows.map((r) => (r.date_iso || '').slice(5)),
            values: weightRows.map((r) => r.weight_kg),
            stats: [
              { label: 'EMA trend', value: w.ema_kg !== null && w.ema_kg !== undefined ? `${w.ema_kg.toFixed(1)} kg` : '—' },
              { label: 'Pace', value: w.weekly_rate_kg !== null && w.weekly_rate_kg !== undefined ? `${w.weekly_rate_kg > 0 ? '+' : ''}${w.weekly_rate_kg.toFixed(2)} kg/wk` : '—' },
              { label: 'To goal', value: w.to_goal_kg !== null && w.to_goal_kg !== undefined ? `${w.to_goal_kg > 0 ? '+' : ''}${w.to_goal_kg.toFixed(1)} kg` : '—' },
              { label: '30d delta', value: w.delta_30d !== null && w.delta_30d !== undefined ? `${w.delta_30d > 0 ? '+' : ''}${w.delta_30d.toFixed(2)} kg` : '—' },
            ],
            stages: [],
            factors: [],
            note: 'Sparse weight readings with smoothed EMA trend and Garmin target goal line (when set).',
          };
        }
        case 'vo2': {
          const vo2Rows = trend.vo2_max || [];
          const vo2 = t.vo2_max;
          return {
            title: 'VO2 max',
            latest: vo2 && vo2.value !== null ? vo2.value.toFixed(1) : '—',
            badge: vo2 && vo2.recorded_date ? `Updated ${vo2.days_ago}d ago` : 'Sparse readings',
            badgeColor: 'var(--c-vo2)',
            type: 'line',
            colorVar: '--c-vo2',
            sparse: true,
            labels: vo2Rows.map((r) => (r.date_iso || '').slice(5)),
            values: vo2Rows.map((r) => r.vo2_max_generic ?? r.vo2_max_running ?? r.vo2_max_cycling ?? null),
            stats: [
              { label: 'Sport', value: vo2 && vo2.sport ? vo2.sport : '—' },
              { label: 'Fitness Age', value: vo2 && vo2.fitness_age ? vo2.fitness_age.toFixed(1) : '—' },
              { label: 'Achievable', value: vo2 && vo2.achievable_fitness_age ? vo2.achievable_fitness_age.toFixed(1) : '—' },
              { label: 'Readings', value: String(vo2Rows.length) },
            ],
            stages: [],
            factors: [],
            note: 'Sparse VO2 max readings from Garmin Connect Personal API.',
          };
        }
        case 'hrv': {
          const blLow = makeSeries((r) => r.hrv_baseline_low);
          const blHigh = makeSeries((r) => r.hrv_baseline_upper);
          const hasBand = blLow.some((v) => v !== null && v !== undefined) && blHigh.some((v) => v !== null && v !== undefined);
          const hrvLow = t.hrv_baseline_low;
          const hrvHigh = t.hrv_baseline_upper;
          const hrvCur = t.hrv_last_night;
          const actionHint = hrvCur !== null && hrvCur !== undefined && hrvLow !== null && hrvLow !== undefined
            ? (hrvCur < hrvLow ? 'Below baseline — ease off' : 'Balanced — normal load')
            : (t.hrv_status || '');
          return {
            title: 'HRV Night Avg',
            latest: hrvCur !== null && hrvCur !== undefined ? `${Math.round(hrvCur)} ms` : '—',
            badge: actionHint,
            badgeColor: hrvCur !== null && hrvLow !== null && hrvLow !== undefined && hrvCur < hrvLow ? 'var(--warning)' : 'var(--success)',
            type: 'line',
            colorVar: '--c-hrv',
            labels,
            values: makeSeries((r) => r.hrv_last_night),
            bandLow: hasBand ? blLow : null,
            bandHigh: hasBand ? blHigh : null,
            stats: [
              { label: 'Corridor', value: hrvLow && hrvHigh ? `${Math.round(hrvLow)}–${Math.round(hrvHigh)} ms` : '—' },
              { label: '7d weekly', value: t.hrv_weekly_avg ? `${Number(t.hrv_weekly_avg).toFixed(1)} ms` : '—' },
              { label: '28d median', value: med28.hrv_last_night ? `${med28.hrv_last_night} ms` : '—' },
              { label: 'Delta', value: b.hrv_delta_pct !== null && b.hrv_delta_pct !== undefined ? `${b.hrv_delta_pct > 0 ? '+' : ''}${b.hrv_delta_pct}%` : '—' },
            ],
            stages: [],
            factors: [],
            note: 'Green band shows Garmin personal balanced corridor; 2–3 nights below it signals easing training load.',
          };
        }
        case 'load': {
          const acwr = t.acwr || {};
          const insufficient = !acwr.status || acwr.status === 'insufficient_data';
          return {
            title: 'Load Ratio (ACWR)',
            latest: acwr.ratio !== null && acwr.ratio !== undefined ? acwr.ratio.toFixed(2) : '—',
            badge: this.formatAcwrStatus(acwr.status),
            badgeColor: acwr.status === 'optimal' ? 'var(--success)' : 'var(--c-load)',
            type: 'line',
            colorVar: '--c-load',
            labels,
            values: makeSeries((r) => r.acwr),
            emptyMessage: insufficient ? 'Needs at least 14 days of activity history to calculate Load Ratio (ACWR).' : '',
            stats: [
              { label: 'Acute (7d)', value: acwr.acute_7d !== undefined ? String(acwr.acute_7d) : '—' },
              { label: 'Chronic (wk)', value: insufficient ? '—' : (acwr.chronic_28d_weekly !== undefined ? String(acwr.chronic_28d_weekly) : '—') },
              { label: 'Target zone', value: '0.8 – 1.3' },
              { label: 'Source', value: 'TrainingLoad' },
            ],
            stages: [],
            factors: [],
            note: 'Proxy ratio from activityTrainingLoad: 7d acute load divided by 28d weekly average.',
          };
        }
        default: {
          const values = makeSeries((r) => r.steps);
          const goalSeries = makeSeries((r) => r.step_goal);
          const hasGoalSeries = goalSeries.some((g) => g !== null && g !== undefined);
          let goalHits = 0;
          let goalTotal = 0;
          for (let i = 0; i < values.length; i += 1) {
            if (values[i] !== null && values[i] !== undefined && goalSeries[i] !== null && goalSeries[i] !== undefined) {
              goalTotal += 1;
              if (values[i] >= goalSeries[i]) goalHits += 1;
            }
          }
          const stepVals = values.filter((v) => v !== null && v !== undefined);
          const rangeAvg = stepVals.length > 0
            ? stepVals.reduce((acc, v) => acc + v, 0) / stepVals.length
            : (days === 7 ? b.steps_7d_avg : null);
          return {
            title: 'Steps',
            latest: this.fmtInt(t.steps),
            badge: rangeAvg !== null && rangeAvg !== undefined ? `${Math.round(rangeAvg).toLocaleString()} avg · ${this.range}` : '',
            badgeColor: 'var(--c-steps)',
            type: 'bar',
            goal: hasGoalSeries ? null : (t.step_goal || 10000),
            goalSeries: hasGoalSeries ? goalSeries : null,
            colorVar: '--c-steps',
            labels,
            values,
            stats: [
              { label: 'Goal', value: this.fmtInt(t.step_goal || 10000) },
              { label: 'Distance', value: this.fmtDistance(t.distance_m) },
              { label: 'Goal hit', value: goalTotal > 0 ? `${goalHits}/${goalTotal}d` : '—' },
              { label: `${this.range} avg`, value: rangeAvg !== null && rangeAvg !== undefined ? Math.round(rangeAvg).toLocaleString() : '—' },
            ],
            stages: [],
            factors: [],
            note: 'Bright bar highlights the latest day; dashed line tracks Garmin daily Auto Goal.',
          };
        }
      }
    },

    updateSpotlightState() {
      const cfg = this.buildMetricConfig();
      const nonNullCount = (cfg.values || []).filter((v) => v !== null && v !== undefined).length;
      this.spotlight = {
        ...cfg,
        hasData: nonNullCount > 0,
        emptyMessage: nonNullCount === 0
          ? (this.trendsError || cfg.emptyMessage || (this.range === '7d' ? 'No readings in last 7d — try 30d or 90d.' : 'No readings recorded in this range.'))
          : '',
      };
    },

    drawSpotlight(animate = true) {
      if (this.tab !== 'today' || !window.Chart) return;
      if (!this.spotlight.hasData) {
        for (const key of ['mobile', 'desktop']) {
          if (_charts[key]) {
            _charts[key].destroy();
            _charts[key] = null;
          }
        }
        return;
      }
      const cfg = this.spotlight;
      const accent = cssVar(cfg.colorVar || '--c-steps');
      const textMuted = cssVar('--text-muted');
      const borderCol = cssVar('--border');

      const targets = [
        ['mobile', this.$refs.canvasMobile],
        ['desktop', this.$refs.canvasDesktop],
      ];

      for (const [key, canvas] of targets) {
        if (!canvas || canvas.offsetParent === null) {
          if (_charts[key]) {
            _charts[key].destroy();
            _charts[key] = null;
          }
          continue;
        }
        if (_charts[key]) {
          _charts[key].destroy();
          _charts[key] = null;
        }
        const ctx = canvas.getContext('2d');
        const values = cfg.values;
        const labels = cfg.labels;
        const lastNonNullIdx = values.reduce((acc, v, i) => (v !== null && v !== undefined ? i : acc), -1);
        const baseRadius = values.length > 35 ? 2 : 3.5;

        const dataset = cfg.type === 'bar'
          ? {
              label: cfg.title,
              order: 1,
              data: values,
              borderRadius: 6,
              borderSkipped: false,
              maxBarThickness: 34,
              backgroundColor(context) {
                const { chart, dataIndex } = context;
                const area = chart.chartArea;
                if (!area) return hexToRgba(accent, 0.7);
                const isLast = dataIndex === lastNonNullIdx;
                const grad = chart.ctx.createLinearGradient(0, area.top, 0, area.bottom);
                grad.addColorStop(0, hexToRgba(accent, isLast ? 1.0 : 0.58));
                grad.addColorStop(1, hexToRgba(accent, isLast ? 0.65 : 0.16));
                return grad;
              },
            }
          : {
              label: cfg.title,
              order: 1,
              data: values,
              borderColor: accent,
              borderWidth: 2.5,
              borderDash: cfg.sparse ? [5, 5] : [],
              backgroundColor: cfg.sparse ? 'transparent' : hexToRgba(accent, 0.16),
              fill: !cfg.sparse,
              tension: 0.3,
              spanGaps: Boolean(cfg.sparse),
              pointRadius: values.map((v, i) => (v === null || v === undefined ? 0 : (i === lastNonNullIdx ? 4.5 : baseRadius))),
              pointBackgroundColor: accent,
              pointBorderWidth: 0,
            };

        const datasets = [dataset];
        if (Array.isArray(cfg.bandLow) && Array.isArray(cfg.bandHigh)) {
          const greenBand = cssVar('--success') || '#2dd48f';
          datasets.push({
            type: 'line',
            label: 'Balanced low',
            order: 3,
            data: cfg.bandLow,
            borderColor: hexToRgba(greenBand, 0.35),
            borderWidth: 1,
            borderDash: [4, 4],
            fill: false,
            tension: 0.2,
            spanGaps: true,
            pointRadius: 0,
            pointHoverRadius: 0,
          });
          datasets.push({
            type: 'line',
            label: 'Balanced upper',
            order: 2,
            data: cfg.bandHigh,
            borderColor: hexToRgba(greenBand, 0.35),
            borderWidth: 1,
            borderDash: [4, 4],
            backgroundColor: hexToRgba(greenBand, 0.14),
            fill: '-1',
            tension: 0.2,
            spanGaps: true,
            pointRadius: 0,
            pointHoverRadius: 0,
          });
        }
        if (Array.isArray(cfg.goalSeries) && cfg.goalSeries.some((v) => v !== null && v !== undefined)) {
          datasets.push({
            type: 'line',
            label: 'Auto Goal',
            order: 0,
            data: cfg.goalSeries,
            borderColor: hexToRgba(textMuted, 0.85),
            borderWidth: 1.75,
            borderDash: [5, 4],
            fill: false,
            tension: 0.2,
            spanGaps: false,
            pointRadius: 0,
            pointHoverRadius: 3.5,
            pointBackgroundColor: textMuted,
          });
        }

        _charts[key] = new window.Chart(ctx, {
          type: cfg.type === 'bar' ? 'bar' : 'line',
          data: { labels, datasets },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: animate ? { duration: 200 } : false,
            interaction: { mode: 'index', intersect: false },
            layout: { padding: { left: 4, right: 4, top: 8, bottom: 2 } },
            plugins: {
              legend: { display: false },
              tooltip: {
                enabled: true,
                padding: 9,
                cornerRadius: 8,
                titleFont: { size: 12, weight: '600' },
                bodyFont: { size: 13, weight: '700' },
              },
              goalLine: cfg.goal ? { value: cfg.goal, color: hexToRgba(textMuted, 0.7) } : { value: null },
            },
            scales: {
              x: {
                grid: { display: false },
                border: { display: false },
                ticks: {
                  color: textMuted,
                  font: { size: 12, weight: '600' },
                  maxTicksLimit: 7,
                  maxRotation: 0,
                },
              },
              y: {
                position: 'right',
                beginAtZero: cfg.type === 'bar',
                grid: { color: borderCol, tickLength: 0 },
                border: { display: false, dash: [3, 4] },
                ticks: {
                  color: textMuted,
                  font: { size: 12, weight: '600' },
                  maxTicksLimit: 4,
                  padding: 8,
                  callback: (val) => (val >= 1000 ? `${Math.round(val / 1000)}k` : val),
                },
              },
            },
          },
        });
      }
    },

    briefBadgeLabel(brief) {
      if (!brief || !brief.status_badge) return 'AI Coach';
      if (brief.status_badge === 'green') return 'Good to push';
      if (brief.status_badge === 'yellow') return 'Steady day';
      if (brief.status_badge === 'red') return 'Recover';
      return brief.status_badge;
    },

    signalStatusStyle(hs) {
      const st = hs ? hs.status : 'ok';
      if (st === 'alert') return 'background:rgba(244,91,105,0.16);color:var(--error);';
      if (st === 'watch') return 'background:rgba(245,185,66,0.16);color:var(--warning);';
      return 'background:rgba(45,212,143,0.16);color:var(--success);';
    },

    sleepVerdictStyle(si) {
      const v = si ? si.verdict : '';
      if (v === 'Restorative') return 'background:rgba(45,212,143,0.16);color:var(--success);';
      if (v === 'Short / Debt' || v === 'Restless') return 'background:rgba(245,185,66,0.16);color:var(--warning);';
      return 'background:rgba(129,140,248,0.16);color:var(--c-sleep);';
    },

    fmtSignedMin(val) {
      if (val === null || val === undefined || Number.isNaN(Number(val))) return '—';
      const n = Math.round(Number(val));
      const sign = n > 0 ? '+' : (n < 0 ? '−' : '');
      const abs = Math.abs(n);
      const h = Math.floor(abs / 60);
      const m = abs % 60;
      return h > 0 ? `${sign}${h}h ${m}m` : `${sign}${m}m`;
    },

    fmtMinutesHM(val) {
      if (val === null || val === undefined || Number.isNaN(Number(val))) return '—';
      const total = Math.round(Number(val));
      const h = Math.floor(total / 60);
      const m = total % 60;
      return h > 0 ? `${h}h ${m}m` : `${m}m`;
    },

    sleepIntelNote() {
      const si = this.insights.sleep_intelligence;
      if (!si) return '';
      const parts = [];
      if (si.sleep_avg_hr) parts.push(`Sleep HR ${Math.round(si.sleep_avg_hr)} bpm`);
      if (si.sleep_avg_stress !== null && si.sleep_avg_stress !== undefined) parts.push(`Sleep stress ${Math.round(si.sleep_avg_stress)}`);
      if (si.awake_count !== null && si.awake_count !== undefined) parts.push(`${si.awake_count} awakenings`);
      if (si.nap_min > 0) parts.push(`Nap ${si.nap_min}m`);
      return parts.length ? parts.join(' · ') : '7d debt compares slept hours against Garmin sleepNeed.';
    },

    fitnessAgeGap() {
      const fa = this.insights.fitness_age;
      if (!fa || fa.chronological_age === null || fa.chronological_age === undefined) return '—';
      const diff = fa.fitness_age - fa.chronological_age;
      return `${diff > 0 ? '+' : ''}${diff.toFixed(1)} yrs`;
    },

    fmtLeverValue(lv) {
      const cur = lv.value !== null && lv.value !== undefined ? String(lv.value) : '—';
      if (lv.target_value !== null && lv.target_value !== undefined) {
        return `${cur} → ${lv.target_value}`;
      }
      return cur;
    },

    zoneMixSummary() {
      const zm = this.insights.cardio_load && this.insights.cardio_load.zone_mix_30d;
      if (!zm) return 'No zone data in 30d';
      return `${Math.round(zm.easy_pct)}% easy / ${Math.round(zm.hard_pct)}% hard · ${zm.total_min}m`;
    },

    cardioEffText() {
      const ce = this.insights.cardio_load && this.insights.cardio_load.cardio_efficiency;
      if (!ce) return '—';
      const delta = ce.delta_pct !== null && ce.delta_pct !== undefined ? ` (${ce.delta_pct > 0 ? '+' : ''}${ce.delta_pct}%)` : '';
      return `${ce.current_30d.toFixed(2)}${delta}`;
    },

    monotonyText() {
      const cl = this.insights.cardio_load;
      if (!cl || cl.monotony_7d === null || cl.monotony_7d === undefined) return '—';
      return `${cl.monotony_7d.toFixed(2)} / ${cl.strain_7d ?? '—'}`;
    },

    stressBalanceText() {
      const sb = this.insights.cardio_load && this.insights.cardio_load.stress_balance_7d;
      if (!sb || (sb.rest_pct === null && sb.high_pct === null)) return '—';
      return `${sb.rest_pct !== null ? Math.round(sb.rest_pct) + '%' : '—'} / ${sb.high_pct !== null ? Math.round(sb.high_pct) + '%' : '—'}`;
    },

    latestBrief() {
      return this.briefs.length > 0 ? this.briefs[0] : null;
    },

    olderBriefs() {
      return this.briefs.length > 1 ? this.briefs.slice(1) : [];
    },

    fmtBriefMeta(b) {
      if (!b) return '';
      const parts = [b.model || ''];
      if (b.input_tokens !== null && b.input_tokens !== undefined) {
        parts.push(`${b.input_tokens}/${b.output_tokens ?? '—'} tok`);
      }
      if (b.cost_usd !== null && b.cost_usd !== undefined) {
        parts.push(`$${Number(b.cost_usd).toFixed(4)}`);
      }
      if (b.latency_ms !== null && b.latency_ms !== undefined) {
        parts.push(`${b.latency_ms}ms`);
      }
      return parts.filter(Boolean).join(' · ');
    },

    insightTiles() {
      const hs = this.insights.health_signals;
      const si = this.insights.sleep_intelligence;
      const fa = this.insights.fitness_age;
      const cl = this.insights.cardio_load;
      const zm = cl && cl.zone_mix_30d;
      const ce = cl && cl.cardio_efficiency;

      const anomalyCount = hs ? hs.anomaly_count : 0;
      const vitalsVal = !hs ? '—' : (anomalyCount >= 3 ? 'Check' : (anomalyCount === 2 ? 'Watch' : 'Normal'));
      const vitalsSub = !hs ? 'No data' : (anomalyCount > 0 ? `${anomalyCount} flag${anomalyCount === 1 ? '' : 's'}` : '5/5 ok');
      const vitalsTone = anomalyCount >= 3 ? 'var(--error)' : (anomalyCount >= 1 ? 'var(--warning)' : 'var(--success)');

      const sleepVal = si ? si.verdict : '—';
      const sleepSub = si && si.sleep_debt_7d_min !== null && si.sleep_debt_7d_min !== undefined
        ? `${this.fmtSignedMin(si.sleep_debt_7d_min)} debt`
        : (si && si.next_sleep_need_min ? `Need ${this.fmtMinutesHM(si.next_sleep_need_min)}` : '—');
      const sleepTone = si && (si.verdict === 'Short / Debt' || si.verdict === 'Restless')
        ? 'var(--warning)'
        : (si && si.verdict === 'Restorative' ? 'var(--success)' : 'var(--text-muted)');

      const faVal = fa && fa.fitness_age !== null ? fa.fitness_age.toFixed(1) : '—';
      const faSub = fa && fa.achievable_fitness_age !== null ? `Target ${fa.achievable_fitness_age.toFixed(1)}` : '—';

      const cardioVal = zm ? `${Math.round(zm.easy_pct)}% easy` : '—';
      const cardioSub = ce && ce.delta_pct !== null && ce.delta_pct !== undefined
        ? `${ce.delta_pct > 0 ? '+' : ''}${ce.delta_pct}% aerobic`
        : (zm ? `${zm.total_min}m · 30d` : '30d zones');
      const cardioTone = ce && ce.delta_pct !== null && ce.delta_pct >= 0 ? 'var(--success)' : 'var(--text-muted)';

      return [
        { id: 'vitals', label: 'Vitals', value: vitalsVal, sub: vitalsSub, tone: vitalsTone, accent: vitalsTone },
        { id: 'sleep', label: 'Sleep', value: sleepVal, sub: sleepSub, tone: sleepTone, accent: 'var(--c-sleep)' },
        { id: 'fitness', label: 'Fitness Age', value: faVal, sub: faSub, tone: 'var(--text-muted)', accent: 'var(--c-vo2)' },
        { id: 'cardio', label: 'Cardio Mix', value: cardioVal, sub: cardioSub, tone: cardioTone, accent: 'var(--c-steps)' },
      ];
    },

    visibleVitals() {
      const hs = this.insights.health_signals;
      if (!hs || !Array.isArray(hs.signals)) return [];
      if (this.showAllVitals) return hs.signals;
      return hs.signals.filter((s) => s.status === 'flagged');
    },

    actionableLevers() {
      const fa = this.insights.fitness_age;
      if (!fa || !Array.isArray(fa.levers)) return [];
      return fa.levers.filter((lv) => lv.target_value !== null && lv.target_value !== undefined);
    },

    aerobicTrendLabel() {
      const ce = this.insights.cardio_load && this.insights.cardio_load.cardio_efficiency;
      if (!ce) return '—';
      if (ce.delta_pct === null || ce.delta_pct === undefined) return 'Building baseline';
      if (ce.delta_pct >= 1.0) return `+${ce.delta_pct}% improving`;
      if (ce.delta_pct <= -1.0) return `${ce.delta_pct}% dipping`;
      return `${ce.delta_pct > 0 ? '+' : ''}${ce.delta_pct}% steady`;
    },

    loadVarietyLabel() {
      const m = this.insights.cardio_load && this.insights.cardio_load.monotony_7d;
      if (m === null || m === undefined) return '—';
      if (m < 1.5) return 'Good';
      if (m <= 2.0) return 'Moderate';
      return 'Monotonous';
    },

    highStressLabel() {
      const sb = this.insights.cardio_load && this.insights.cardio_load.stress_balance_7d;
      if (!sb || sb.high_pct === null || sb.high_pct === undefined) return '—';
      const restPart = sb.rest_pct !== null && sb.rest_pct !== undefined ? ` (rest ${Math.round(sb.rest_pct)}%)` : '';
      return `${Math.round(sb.high_pct)}%${restPart}`;
    },

    weeklyOrStreakTitle() {
      const st = this.insights.cardio_load && this.insights.cardio_load.streaks;
      return st && st.step_goal_days >= 1 ? 'Step streak' : 'Weekly active';
    },

    weeklyActiveOrStreakLabel() {
      const cl = this.insights.cardio_load;
      if (!cl) return '—';
      if (cl.streaks && cl.streaks.step_goal_days >= 1) {
        return `${cl.streaks.step_goal_days}d in a row`;
      }
      const wi = cl.weekly_intensity;
      if (!wi || wi.minutes === null || wi.minutes === undefined) return '—';
      return `${wi.minutes} / ${wi.goal_min}m`;
    },

    streakText() {
      const st = this.insights.cardio_load && this.insights.cardio_load.streaks;
      if (!st) return '—';
      return `${st.step_goal_days}d steps`;
    },

    briefBadgeStyle(brief) {
      const badge = brief ? brief.status_badge : '';
      if (badge === 'green') return 'background:rgba(45,212,143,0.16);color:var(--success);';
      if (badge === 'yellow') return 'background:rgba(245,185,66,0.16);color:var(--warning);';
      if (badge === 'red') return 'background:rgba(244,91,105,0.16);color:var(--error);';
      return 'background:rgba(56,189,248,0.16);color:var(--primary);';
    },

    formatAcwrStatus(status) {
      if (status === 'optimal') return 'Optimal (0.8–1.3)';
      if (status === 'low') return 'Low (<0.8)';
      if (status === 'elevated') return 'Elevated (1.3–1.5)';
      if (status === 'high') return 'High (>1.5)';
      return 'Building history';
    },

    formatActivityType(raw) {
      if (!raw || raw === 'All') return raw || 'Other';
      return raw.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
    },

    formatDate(iso) {
      if (!iso) return '';
      return String(iso).slice(0, 16).replace('T', ' ');
    },

    fmtInt(val) {
      if (val === null || val === undefined || Number.isNaN(Number(val))) return '—';
      return Math.round(Number(val)).toLocaleString();
    },

    fmtK(val) {
      const n = Number(val);
      if (!Number.isFinite(n)) return '—';
      if (n >= 1000) return `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}k`;
      return String(Math.round(n));
    },

    fmtDuration(sec) {
      if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return '—';
      const totalMin = Math.round(Number(sec) / 60);
      const h = Math.floor(totalMin / 60);
      const m = totalMin % 60;
      return h > 0 ? `${h}h ${m}m` : `${m}m`;
    },

    fmtDistance(meters) {
      if (meters === null || meters === undefined || Number.isNaN(Number(meters))) return '—';
      return `${(Number(meters) / 1000).toFixed(1)} km`;
    },

    fmtHrPair(avgHr, maxHr) {
      if (!avgHr && !maxHr) return '—';
      return `${avgHr ? Math.round(avgHr) : '—'}/${maxHr ? Math.round(maxHr) : '—'}`;
    },

    fmtSigned(val) {
      if (val === null || val === undefined || Number.isNaN(Number(val))) return '—';
      const n = Math.round(Number(val));
      return n > 0 ? `+${n}` : `${n}`;
    },
  };
}
