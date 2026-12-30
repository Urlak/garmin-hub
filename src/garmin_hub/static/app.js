/* Alpine.js state + Chart.js renderer for garmin-hub (100% local, zero external CDNs). */

const _charts = { mobile: null, desktop: null, hrrTrend: null, yearTrajectory: null, yearSports: null, activityFit: null };

const referenceOverlayPlugin = {
  id: 'referenceOverlay',
  beforeDatasetsDraw(chart, _args, pluginOptions) {
    const band = pluginOptions && pluginOptions.targetBand;
    if (!band || band.min === null || band.min === undefined || band.max === null || band.max === undefined) return;
    const yScale = chart.scales.y;
    const area = chart.chartArea;
    if (!yScale || !area) return;
    const yTop = Math.max(area.top, yScale.getPixelForValue(band.max));
    const yBot = Math.min(area.bottom, yScale.getPixelForValue(band.min));
    if (yBot <= yTop) return;
    const ctx = chart.ctx;
    ctx.save();
    ctx.fillStyle = band.color || 'rgba(45, 212, 143, 0.20)';
    ctx.fillRect(area.left, yTop, area.right - area.left, yBot - yTop);
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = band.borderColor || 'rgba(45, 212, 143, 0.45)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(area.left, yTop);
    ctx.lineTo(area.right, yTop);
    ctx.moveTo(area.left, yBot);
    ctx.lineTo(area.right, yBot);
    ctx.stroke();
    ctx.setLineDash([]);
    if (band.label) {
      ctx.font = '600 10.5px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
      const padX = 5;
      const textW = ctx.measureText(band.label).width;
      const boxY = Math.min(yBot - 15, yTop + 4);
      ctx.fillStyle = band.labelBg || 'rgba(22, 24, 34, 0.72)';
      ctx.fillRect(area.left + 6, boxY, textW + padX * 2, 15);
      ctx.fillStyle = band.labelColor || '#2dd48f';
      ctx.textBaseline = 'middle';
      ctx.fillText(band.label, area.left + 6 + padX, boxY + 7.5);
    }
    ctx.restore();
  },
  afterDatasetsDraw(chart, _args, pluginOptions) {
    const yScale = chart.scales.y;
    const area = chart.chartArea;
    if (!yScale || !area) return;
    const ctx = chart.ctx;

    const active = chart.tooltip && chart.tooltip.getActiveElements
      ? chart.tooltip.getActiveElements()
      : [];
    if (active.length && chart.config.type !== 'bar') {
      const x = active[0].element.x;
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = (pluginOptions && pluginOptions.crosshairColor) || 'rgba(182, 189, 208, 0.45)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x, area.top);
      ctx.lineTo(x, area.bottom);
      ctx.stroke();
      ctx.restore();
    }

    const goal = pluginOptions && pluginOptions.value;
    if (goal === null || goal === undefined) return;
    const y = yScale.getPixelForValue(goal);
    if (y < area.top - 2 || y > area.bottom + 2) return;
    ctx.save();
    ctx.setLineDash([5, 5]);
    ctx.strokeStyle = pluginOptions.color || 'rgba(182, 189, 208, 0.75)';
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.moveTo(area.left, y);
    ctx.lineTo(area.right, y);
    ctx.stroke();
    ctx.setLineDash([]);
    if (pluginOptions.label) {
      ctx.font = '600 10.5px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
      const padX = 5;
      const h = 15;
      const textW = ctx.measureText(pluginOptions.label).width;
      let boxX;
      let boxY;
      let chipW = textW + padX * 2;
      let textOffsetX = padX;
      if (pluginOptions.align === 'top') {
        const band = pluginOptions.targetBand;
        let bandW = 0;
        if (band && band.label) {
          bandW = ctx.measureText(band.label).width + padX * 2 + 6;
        }
        chipW = textW + padX * 2 + 16;
        textOffsetX = padX + 16;
        boxX = area.left + 6 + bandW;
        if (band && band.min !== null && band.min !== undefined && band.max !== null && band.max !== undefined) {
          const yTop = Math.max(area.top, yScale.getPixelForValue(band.max));
          const yBot = Math.min(area.bottom, yScale.getPixelForValue(band.min));
          boxY = Math.min(yBot - h, yTop + 4);
        } else {
          boxY = area.top + 4;
        }
      } else {
        boxY = Math.max(area.top + 1, Math.min(area.bottom - h - 1, y - h - 3 < area.top ? y + 3 : y - h - 3));
        boxX = pluginOptions.align === 'right'
          ? Math.max(area.left + 6, area.right - textW - padX * 2 - 6)
          : area.left + 6;
      }
      ctx.fillStyle = pluginOptions.labelBg || 'rgba(22, 24, 34, 0.85)';
      ctx.fillRect(boxX, boxY, chipW, h);
      if (pluginOptions.align === 'top') {
        ctx.setLineDash([3, 3]);
        ctx.strokeStyle = pluginOptions.color || 'rgba(182, 189, 208, 0.75)';
        ctx.lineWidth = 1.4;
        ctx.beginPath();
        ctx.moveTo(boxX + padX, boxY + h / 2);
        ctx.lineTo(boxX + padX + 12, boxY + h / 2);
        ctx.stroke();
        ctx.setLineDash([]);
      }
      ctx.fillStyle = pluginOptions.labelColor || pluginOptions.color || '#f4f6fb';
      ctx.textBaseline = 'middle';
      ctx.fillText(pluginOptions.label, boxX + textOffsetX, boxY + h / 2);
    }
    ctx.restore();
  },
};

if (window.Chart) {
  window.Chart.register(referenceOverlayPlugin);
}

const METRIC_HELP = {
  body_battery: {
    what: 'Energy reserve from 5–100 combining heart rate variability (HRV), stress, sleep, and activity.',
    healthy: 'Waking up 75–100 is great recovery; ending the day 15–30 is typical.',
    why: 'Low morning recharge means your body didn’t fully reset overnight.',
  },
  steps: {
    what: 'Daily step count vs Garmin’s adaptive daily Auto Goal.',
    healthy: '7,000–10,000+ steps/day supports general health and recovery.',
    why: 'Consistent light movement lowers stress and boosts cardio fitness.',
  },
  sleep: {
    what: 'Total time asleep per night compared against your personal Sleep Need (dashed line).',
    healthy: '7–9 hours most nights with steady bedtime (±30m).',
    why: 'Sleep debt adds up across days and drags down HRV, mood, and focus.',
  },
  active: {
    what: 'Garmin intensity minutes = moderate minutes + 2 × vigorous minutes.',
    healthy: 'At least 150 min/week (roughly 22m/day) meets WHO guidelines.',
    why: 'Vigorous minutes count double and strongly improve Fitness Age.',
  },
  floors: {
    what: 'Floors climbed (each floor ≈ 3 m elevation gain) vs your daily goal.',
    healthy: '10+ floors/day adds easy leg strength and daily activity.',
    why: 'Tracks everyday uphill movement outside formal workouts.',
  },
  readiness: {
    what: '0–100 daily recovery score blending sleep, HRV, resting HR, Body Battery, stress, and 3-day load.',
    healthy: '80+ push hard · 60–79 steady day · <60 prioritize recovery.',
    why: 'A single quick check before deciding how hard to train today.',
  },
  rhr: {
    what: 'Your lowest steady heart rate while resting/sleeping.',
    healthy: 'Lower or steady vs your 28-day norm (dashed line) is good.',
    why: 'A jump of +3 bpm or more often signals fatigue, dehydration, stress, or early illness.',
  },
  weight: {
    what: 'Weigh-ins plotted with a smoothed trend line (EMA) alongside your completed-day average daily burn.',
    healthy: 'Steady 0.25–0.75 kg/wk toward your goal is sustainable.',
    why: 'Daily burn excludes incomplete today and low-wear days. Goal ETA shows when you’ll arrive at your current pace.',
  },
  vo2: {
    what: 'Estimated maximum oxygen uptake (ml/kg/min) during aerobic exercise.',
    healthy: 'Higher is better for age; updates slowly after brisk walks or runs.',
    why: 'One of the strongest markers of long-term cardiovascular health.',
  },
  hrv: {
    what: 'Heart rate variability — tiny millisecond shifts between heartbeats overnight.',
    healthy: 'Stay inside the green shaded personal corridor.',
    why: 'Higher/balanced HRV means a rested nervous system; 2–3 nights below means ease off.',
  },
  load: {
    what: 'Training Form compares your 42-day Fitness against 7-day Fatigue to show morning Freshness before today’s workout. Switch to Load Ratio (ACWR) to see how your last 7 days compare to your 28-day weekly average.',
    healthy: 'Freshness −10 to +5 is optimal steady training; +5 or more is fresh; below −20 means fatigue is building. Load Ratio sweet spot is 0.8–1.3.',
    why: 'Helps decide whether to push today or recover without guessing.',
  },
};

const METRIC_TOOLTIPS = {
  hrv: 'Heart rate variability (HRV): overnight millisecond variation between heartbeats. Higher or balanced is better.',
  rhr: 'Resting heart rate (RHR): lowest steady heart rate while resting or sleeping. Lower or steady is better.',
  vo2: 'VO2 max: estimated maximum oxygen uptake (ml/kg/min) during aerobic exercise. Higher is better.',
  vo2_max: 'VO2 max: estimated maximum oxygen uptake (ml/kg/min) during aerobic exercise. Higher is better.',
  load: 'Training Form (42d Fitness vs 7d Fatigue) and Load Ratio (7d load vs 28d weekly average).',
  body_battery: 'Body Battery: Garmin 5–100 daily energy reserve combining HRV, stress, sleep, and activity.',
  hrr: 'HR Recovery: heart rate drop (bpm) in the first 2 minutes after cardio. Larger drop = faster recovery.',
  spo2: 'SpO2: estimated overnight blood oxygen saturation (%). Normally stays ≥ 90%.',
  bmi: 'Body Mass Index (BMI): weight-to-height ratio (kg/m²).',
  weight: 'Body weight weigh-ins with a smoothed trend line (EMA).',
};

const SIGNAL_HELP = {
  resting_hr: 'Lowest steady heart rate overnight. A rise of +3 bpm or more vs your 28-day norm often reflects fatigue, stress, late alcohol/meals, or coming down with something.',
  hrv: 'Heart rate variability measures nervous-system recovery overnight. Below your personal green corridor means your body is under extra strain.',
  respiration: 'Average breathing rate per minute during sleep. A jump of +1.5 breaths/min above normal can point to fatigue, dry air, congestion, or early illness.',
  spo2_breathing: 'Overnight blood oxygen (Pulse Ox). Average ≥ 95% is healthy; brief single-sample dips (85–89%) on a wrist sensor are commonly strap-shift artifacts. Sustained low average (<94%) or deep dips (<85%) are flagged as alerts.',
  sleep_stress: 'Physiological stress measured overnight (0–100). Below 25 is calm recovery; higher values mean your body stayed revved up from late meals, alcohol, illness, or stress.',
  hr_dip: 'How much your heart rate drops during sleep compared to daytime. A 10–20% drop is healthy; a shallow drop (<10%) often signals incomplete recovery, late meals, alcohol, or stress.',
};

const INSIGHT_CARD_HELP = {
  vitals: {
    title: 'How to read Vitals',
    text: 'Compares key overnight recovery markers (including Sleep HR Dip (vs day)) against your own 28-day norm. Flags highlight what shifted — use them together as an early fatigue or stress check, not a medical diagnosis.',
  },
  sleep: {
    title: 'How to read Sleep Intelligence',
    text: '7d Sleep Balance adds up how far ahead or behind you are vs Garmin’s nightly Sleep Need (8h ≈ 1 night), plus why tonight’s target shifted and when your heart rate hit its overnight low. Efficiency is % of time in bed actually asleep (85%+ is good).',
  },
  fitness: {
    title: 'How to read Fitness Age',
    text: 'Estimates your cardiovascular age from activity, BMI, and resting heart rate. The top levers show which single habit change lowers your Fitness Age the most.',
  },
  cardio: {
    title: 'How to read Cardio Mix',
    text: 'Workout HR zones (Z1–Z5) track recorded cardio time over 30 days — roughly 80% easy / 20% hard builds fitness without burnout. Pace-HR efficiency compares your speed per heartbeat vs the prior 30 days. Intensity min (7d) counts all daily movement where vigorous minutes count double.',
  },
};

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
    activitiesLoading: false,
    activityDetailsCache: {},
    activityDetailsLoading: {},
    fitFetchingId: null,
    fitErrors: {},
    loadError: '',
    trendsError: '',
    syncing: false,
    syncNotice: '',
    darkMode: true,
    headerCollapsed: false,
    tab: 'today',
    metric: 'steps',
    range: '7d',
    ranges: ['7d', '30d', '90d'],
    loadChartMode: 'form',
    aiExpanded: false,
    briefNumbersOpen: false,
    signalsExpanded: false,
    spotlightHelpOpen: false,
    insightHelpOpen: false,
    hrrHelpOpen: false,
    hrrTrendSport: null,
    yearAvailableYears: [],
    yearSummaries: {},
    yearLlmFlag: false,
    selectedYear: null,
    yearReview: null,
    yearLoading: false,
    yearRecalculating: false,
    yearGeneratingAi: false,
    yearError: '',
    yearMetric: 'rhr',
    yearHeatmapMode: 'load',
    yearSelectedCell: null,
    yearDiagOpen: false,
    yearTakeawaysOpen: false,
    yearChaptersOpen: false,
    openSignalHelp: {},
    insightSection: 'vitals',
    reasonsOpen: false,
    briefHistoryOpen: false,
    expandedBriefId: null,
    nowTick: Date.now(),
    buildSha: '',
    snapshot: { meta: {}, today: {}, baselines: {}, series: {}, recent_activities: [], insights: {}, llm_brief: null },
    insights: {},
    meta: { stale: false, stale_hours: null, last_error: null, api_key_warning: false, api_key_days_left: null, api_key_expires_at: null },
    today: {},
    trendsCache: {},
    activities: [],
    activityPrs: { by_sport: {}, pr_badges_by_activity: {} },
    activityHrrBySport: {},
    latestTrainingContext: null,
    trainingContextBySport: {},
    activityRange: '90d',
    activityRanges: ['7d', '30d', '90d'],
    activityAvailableYears: [],
    activitiesCache: {},
    workoutReviewsByActivity: {},
    openActivityReviewId: null,
    generatingBrief: false,
    generatingActivityId: null,
    briefErrorByActivity: {},
    activityTypes: ['All'],
    activityFilter: 'All',
    expandedActivityId: null,
    briefs: [],
    dailyRings: [],
    recoveryCards: [],
    activityBars: [],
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
      const themeMeta = document.querySelector('meta[name="theme-color"]');
      if (themeMeta) themeMeta.setAttribute('content', this.darkMode ? '#161822' : '#ffffff');
      this._lastIsDesktop = window.innerWidth >= 1024;
      this._lastRefreshAt = 0;
      this._lastScrollY = window.scrollY;
      let scrollRaf = null;
      window.addEventListener('scroll', () => {
        if (scrollRaf !== null) return;
        scrollRaf = requestAnimationFrame(() => {
          scrollRaf = null;
          const y = window.scrollY;
          if (Math.abs(y - this._lastScrollY) > 6) {
            this._clearChartTooltips();
          }
          if (window.innerWidth >= 640 || y <= 40) {
            this.headerCollapsed = false;
          } else if (y > this._lastScrollY + 6) {
            if (this.$refs.headerTop) {
              const h = this.$refs.headerTop.getBoundingClientRect().height + 8;
              document.documentElement.style.setProperty('--header-hide', `${h}px`);
            }
            this.headerCollapsed = true;
          } else if (y < this._lastScrollY - 6) {
            this.headerCollapsed = false;
          }
          this._lastScrollY = y;
        });
      }, { passive: true });

      document.addEventListener('pointerdown', (e) => {
        if (!e.target || !e.target.closest('canvas')) {
          this._clearChartTooltips();
        }
      }, { passive: true });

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

      this._loadHealthBuild();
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
        this.insightSection = this._pickInitialInsightSection();
        this.nowTick = Date.now();
        this._lastRefreshAt = this.nowTick;
        await this.ensureTrends(7);
        this.rebuildCards();
        this.updateSpotlightState();
      } catch (err) {
        this.loadError = `Failed to load dashboard data: ${err.message}`;
      } finally {
        this.loading = false;
        this.$nextTick(() => requestAnimationFrame(() => this.drawSpotlight()));
      }
    },

    async refreshData() {
      this._loadHealthBuild();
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
        } else if (this.tab === 'insights') {
          await this.loadBriefs();
          this.$nextTick(() => requestAnimationFrame(() => this.drawHrrTrendChart(false)));
        } else if (this.tab === 'year') {
          await this.loadYearReviews(true);
        }
      } catch (_err) {
        // Ignore transient background refresh errors
      }
    },

    _clearChartTooltips() {
      for (const chart of Object.values(_charts)) {
        if (!chart || !chart.tooltip || !chart.tooltip.getActiveElements) continue;
        if (chart.tooltip.getActiveElements().length > 0) {
          chart.setActiveElements([]);
          chart.tooltip.setActiveElements([], { x: 0, y: 0 });
          chart.update('none');
        }
      }
    },

    toggleTheme() {
      this.darkMode = !this.darkMode;
      safeStorageSet('garmin_hub_theme', this.darkMode ? 'dark' : 'light');
      document.documentElement.classList.toggle('theme-light', !this.darkMode);
      document.body.classList.toggle('theme-light', !this.darkMode);
      const themeMeta = document.querySelector('meta[name="theme-color"]');
      if (themeMeta) themeMeta.setAttribute('content', this.darkMode ? '#161822' : '#ffffff');
      this.$nextTick(() => {
        this.drawSpotlight(false);
        this.drawHrrTrendChart(false);
        this.drawYearCharts(false);
        if (this.tab === 'activities' && this.expandedActivityId) {
          this.drawActivityFitChart(this.expandedActivityId);
        }
      });
    },

    async setTab(nextTab) {
      this.tab = nextTab;
      if (nextTab === 'activities' && this.activities.length === 0) {
        await this.loadActivities();
      } else if (nextTab === 'insights') {
        if (this.briefs.length === 0) {
          await this.loadBriefs();
        }
        this.$nextTick(() => requestAnimationFrame(() => this.drawHrrTrendChart(false)));
      } else if (nextTab === 'year') {
        if (!this.yearReview) {
          await this.loadYearReviews();
        } else {
          this.$nextTick(() => requestAnimationFrame(() => this.drawYearCharts(false)));
        }
      } else if (nextTab === 'today') {
        this.$nextTick(() => requestAnimationFrame(() => this.drawSpotlight(false)));
      }
      window.scrollTo({ top: 0, behavior: 'smooth' });
    },

    _metricToInsightSection(metric) {
      const m = String(metric || '').trim().toLowerCase();
      if (m === 'sleep' || m === 'sleep_debt') return this.isDomainAvailable('sleep') ? 'sleep' : 'vitals';
      if (m === 'vitals' || m === 'hrv' || m === 'stress') return 'vitals';
      if (m === 'acwr' || m === 'load' || m === 'steps') return 'cardio';
      if (m === 'fitness' || m === 'vo2' || m === 'weight') return 'fitness';
      return this._pickInitialInsightSection();
    },

    async openInsightsFocused() {
      const drivers = this.insightsDrivers();
      const targetSection = drivers.length > 0
        ? this._metricToInsightSection(drivers[0].metric)
        : this._pickInitialInsightSection();
      this.tab = 'insights';
      this.insightSection = targetSection;
      this.insightHelpOpen = false;
      if (this.briefs.length === 0) {
        await this.loadBriefs();
      }
      this.$nextTick(() => {
        requestAnimationFrame(() => this.drawHrrTrendChart(false));
        const el = document.getElementById('insights-drivers');
        if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
    },

    focusDriverSection(metric) {
      this.setInsightSection(this._metricToInsightSection(metric));
      this.$nextTick(() => {
        const el = document.getElementById('insights-detail-anchor');
        if (el) el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      });
    },

    async selectMetric(id, scrollToChart) {
      this.metric = id;
      this.spotlightHelpOpen = false;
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
      const days = parseInt(nextRange, 10);
      await this.ensureTrends(days);
      this.range = nextRange;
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

    activityMoreOptions() {
      const opts = [
        { value: '180d', label: '180d' },
        { value: '365d', label: 'Last 12m' },
      ];
      for (const yr of this.activityAvailableYears || []) {
        opts.push({ value: `y:${yr}`, label: String(yr) });
      }
      return opts;
    },

    isActivityMoreSelected() {
      return !this.activityRanges.includes(this.activityRange);
    },

    async loadActivities(force = false, targetRange = null) {
      const key = targetRange || this.activityRange;
      if (!force && this.activitiesCache[key]) {
        this.activityRange = key;
        const cached = this.activitiesCache[key];
        this._applyActivities(
          cached.items || cached,
          cached.prs || this.activityPrs,
          cached.hrrBySport || {},
          cached.latestTrainingContext || null,
          cached.trainingContextBySport || {},
          cached.workoutReviews || {},
        );
        return;
      }
      let url = '';
      if (String(key).startsWith('y:')) {
        const year = parseInt(String(key).slice(2), 10);
        url = `/api/activities?year=${year}&limit=400`;
      } else {
        const days = key === 'all' ? 365 : parseInt(key, 10);
        const limit = days >= 180 ? 300 : 100;
        url = `/api/activities?days=${days}&limit=${limit}`;
      }
      this.activitiesLoading = true;
      this._activitiesReqKey = key;
      try {
        const resp = await fetch(url, { cache: 'no-store' });
        if (!resp.ok) return;
        const data = await resp.json();
        if (Array.isArray(data.available_years) && data.available_years.length > 0) {
          this.activityAvailableYears = data.available_years;
        }
        const items = data.activities || [];
        const prs = data.prs || { by_sport: {}, pr_badges_by_activity: {} };
        const hrrBySport = data.hrr_by_sport || {};
        const latestTrainingContext = data.latest_training_context || null;
        const trainingContextBySport = data.training_context_by_sport || {};
        const workoutReviews = data.workout_reviews || {};
        this.activitiesCache[key] = { items, prs, hrrBySport, latestTrainingContext, trainingContextBySport, workoutReviews };
        if (this._activitiesReqKey === key) {
          this.activityRange = key;
          this._applyActivities(items, prs, hrrBySport, latestTrainingContext, trainingContextBySport, workoutReviews);
        }
      } catch (_err) {
        // Non-fatal UI fetch error
      } finally {
        if (this._activitiesReqKey === key) {
          this.activitiesLoading = false;
        }
      }
    },

    _applyActivities(items, prs = null, hrrBySport = null, latestCtx = null, ctxBySport = null, workoutReviews = null) {
      this.activities = items;
      if (prs) this.activityPrs = prs;
      if (hrrBySport) this.activityHrrBySport = hrrBySport;
      this.latestTrainingContext = latestCtx;
      if (ctxBySport) this.trainingContextBySport = ctxBySport;
      if (workoutReviews) this.workoutReviewsByActivity = workoutReviews;
      const types = new Set(['All']);
      for (const a of this.activities) {
        if (a.activity_type) types.add(a.activity_type);
      }
      this.activityTypes = Array.from(types);
      if (!this.activityTypes.includes(this.activityFilter)) {
        this.activityFilter = 'All';
      }
    },

    _normalizeSportKey(raw) {
      const norm = String(raw || '').trim().toLowerCase();
      const map = {
        treadmill_running: 'running',
        trail_running: 'running',
        track_running: 'running',
        indoor_cycling: 'cycling',
        road_biking: 'cycling',
        mountain_biking: 'cycling',
        virtual_ride: 'cycling',
      };
      return map[norm] || norm;
    },

    displayedTrainingContext() {
      if (!this.activityFilter || this.activityFilter === 'All') {
        return this.latestTrainingContext || null;
      }
      const key = this._normalizeSportKey(this.activityFilter);
      if (key === 'walking' || key === 'casual_walking') return null;
      return (this.trainingContextBySport && this.trainingContextBySport[key]) || null;
    },

    trainingStageLabel(ctx) {
      if (!ctx) return '';
      if (ctx.experience_stage === 'first_in_archive') {
        return ctx.days_since_prev ? `First in ${ctx.days_since_prev}d` : 'First in archive';
      }
      if (ctx.experience_stage === 'returning') {
        return `Returning · ${ctx.sessions_90d || 1} in 90d`;
      }
      return `Regular · ${ctx.sessions_90d || 0} in 90d`;
    },

    trainingCoachFacts(ctx) {
      if (!ctx) return [];
      const out = [];
      const push = (label, value) => {
        if (value !== null && value !== undefined && value !== '' && value !== '—') out.push({ label, value });
      };
      const sport = String(ctx.sport || '').toLowerCase();
      if (sport === 'running' && ctx.avg_pace_sec_per_km) {
        const tot = Math.round(Number(ctx.avg_pace_sec_per_km));
        push('Pace', `${Math.floor(tot / 60)}:${String(tot % 60).padStart(2, '0')}/km`);
      } else if (sport === 'floor_climbing' && ctx.elevation_gain_m) {
        push('Elevation', `+${Math.round(Number(ctx.elevation_gain_m))} m`);
      } else if (ctx.duration_s) {
        push('Time', this.fmtDuration(ctx.duration_s));
      }
      if (sport === 'floor_climbing' && ctx.vam_m_per_h) {
        push('Climb rate', `${Math.round(Number(ctx.vam_m_per_h))} m/h`);
      }
      if (ctx.avg_hr) {
        const pct = ctx.pct_max_hr ? ` (${ctx.pct_max_hr}%)` : '';
        push('Avg HR', `${Math.round(Number(ctx.avg_hr))}${pct}`);
      }
      if (sport === 'running' && ctx.cadence_spm) {
        push('Cadence', `${Math.round(Number(ctx.cadence_spm))} spm`);
      }
      if (ctx.easy_pct !== null && ctx.easy_pct !== undefined) {
        push('Easy / Hard', `${Math.round(ctx.easy_pct)}% / ${Math.round(ctx.hard_pct || 0)}%`);
      }
      if (ctx.aerobic_te !== null && ctx.aerobic_te !== undefined) {
        const an = ctx.anaerobic_te !== null && ctx.anaerobic_te !== undefined ? Number(ctx.anaerobic_te).toFixed(1) : '0.0';
        push('Training Effect', `${Number(ctx.aerobic_te).toFixed(1)} / ${an}`);
      }
      if (ctx.training_load !== null && ctx.training_load !== undefined) {
        push('Load', String(Math.round(Number(ctx.training_load))));
      }
      if (ctx.hrr && !ctx.hrr.cooldown_detected && !ctx.hrr.is_strength) {
        if (ctx.hrr.hrr_5m_bpm !== null && ctx.hrr.hrr_5m_bpm !== undefined) {
          push('HR Recovery (5m)', `${ctx.hrr.hrr_5m_bpm} bpm drop`);
        } else if (ctx.hrr.hrr_2m_bpm !== null && ctx.hrr.hrr_2m_bpm !== undefined) {
          push('HR Recovery (2m)', `${ctx.hrr.hrr_2m_bpm} bpm drop`);
        }
      }
      return out;
    },

    matchingWorkoutReview(ctx) {
      if (!ctx || !ctx.activity_id) return null;
      const actId = String(ctx.activity_id);
      if (this.workoutReviewsByActivity && this.workoutReviewsByActivity[actId]) {
        return this.workoutReviewsByActivity[actId];
      }
      const snapBrief = this.snapshot && this.snapshot.llm_brief ? this.snapshot.llm_brief : null;
      const latest = this.latestBrief();
      const candidates = [snapBrief, latest && latest.summary ? latest.summary : null];
      for (const br of candidates) {
        const wr = br && br.workout_review;
        if (wr && typeof wr === 'object' && String(wr.activity_id || '') === actId) {
          return wr;
        }
      }
      return null;
    },

    activityWorkoutReview(a) {
      if (!a || !a.activity_id) return null;
      return this.matchingWorkoutReview({ activity_id: a.activity_id });
    },

    isTrainingActivity(a) {
      const sport = String((a && a.activity_type) || '').trim().toLowerCase();
      if (!sport || sport === 'walking' || sport === 'casual_walking') return false;
      if (sport === 'hiking') {
        const load = Number(a.training_load || 0);
        const elev = Number(a.elevation_gain_m || 0);
        const maxHr = Number(a.max_hr || 0);
        return !(load < 25 && elev < 150 && maxHr < 130);
      }
      return true;
    },

    briefErrorFor(id) {
      const key = id ? String(id) : '__top__';
      return (this.briefErrorByActivity && this.briefErrorByActivity[key]) || '';
    },

    toggleActivityReview(id) {
      const key = String(id);
      this.openActivityReviewId = this.openActivityReviewId === key ? null : key;
    },

    async triggerManualBrief(activityId = null) {
      if (this.generatingBrief || this.syncing) return;
      const key = activityId ? String(activityId) : '__top__';
      this.generatingBrief = true;
      this.generatingActivityId = activityId ? String(activityId) : null;
      const nextErrs = { ...this.briefErrorByActivity };
      delete nextErrs[key];
      this.briefErrorByActivity = nextErrs;
      const url = activityId
        ? `/api/brief?activity_id=${encodeURIComponent(String(activityId))}`
        : '/api/brief';
      try {
        const resp = await fetch(url, { method: 'POST', cache: 'no-store' });
        let data = {};
        try {
          data = await resp.json();
        } catch (_err) {
          data = {};
        }
        if (!resp.ok) {
          const msg = data.detail || `AI review failed (HTTP ${resp.status}).`;
          this.briefErrorByActivity = { ...this.briefErrorByActivity, [key]: msg };
          return;
        }
        await this.refreshData();
        if (this.tab === 'activities') {
          await this.loadActivities(true);
        }
        if (activityId) {
          this.openActivityReviewId = String(activityId);
        }
      } catch (err) {
        this.briefErrorByActivity = { ...this.briefErrorByActivity, [key]: `AI review failed: ${err.message}` };
      } finally {
        this.generatingBrief = false;
        this.generatingActivityId = null;
      }
    },

    sportHrrBadge() {
      if (!this.activityFilter || this.activityFilter === 'All') return null;
      const sport = this._normalizeSportKey(this.activityFilter);
      if (sport === 'walking' || sport === 'casual_walking' || sport === 'strength_training') return null;
      const stat = this.activityHrrBySport && this.activityHrrBySport[sport];
      if (!stat || stat.avg_2m_bpm === null || stat.avg_2m_bpm === undefined) return null;
      return {
        label: 'Avg HR Recovery (2m)',
        value: `${stat.avg_2m_bpm} bpm`,
        sub: `${stat.count} ${stat.count === 1 ? 'session' : 'sessions'}${stat.trend ? ' · ' + stat.trend : ''}`,
      };
    },

    hrrBadgeStyle(hrr) {
      if (!hrr || hrr.cooldown_detected || hrr.is_strength || !hrr.rating) {
        return 'background:rgba(148,163,184,0.16);color:var(--text-muted);';
      }
      if (hrr.rating === 'Excellent' || hrr.rating === 'Good') {
        return 'background:rgba(45,212,143,0.16);color:var(--success);';
      }
      if (hrr.rating === 'Fair') {
        return 'background:rgba(56,189,248,0.16);color:var(--primary);';
      }
      return 'background:rgba(245,185,66,0.16);color:var(--warning);';
    },

    fmtHrrCalm(hrr) {
      if (!hrr) return '—';
      if (hrr.calm_status === 'reached' && hrr.calm_min !== null && hrr.calm_min !== undefined) {
        return `${hrr.calm_min}m`;
      }
      if (hrr.calm_status === 'over_15m') return '>15m';
      return '—';
    },

    _hrrTrendsPayload() {
      const days = parseInt(this.range, 10);
      const active = this.trendsCache[days];
      if (active && active.hrr_trends) return active.hrr_trends;
      const fallback = Object.values(this.trendsCache).find((t) => t && t.hrr_trends);
      return fallback ? fallback.hrr_trends : null;
    },

    hrrTrendSports() {
      const payload = this._hrrTrendsPayload();
      return payload && Array.isArray(payload.sports) ? payload.sports : [];
    },

    hrrTrendHasData() {
      return this.hrrTrendSports().length > 0;
    },

    selectedHrrSport() {
      const sports = this.hrrTrendSports();
      if (!sports.length) return null;
      if (this.hrrTrendSport) {
        const match = sports.find((s) => s.sport === this.hrrTrendSport);
        if (match) return match;
      }
      const payload = this._hrrTrendsPayload();
      const def = payload && payload.default_sport;
      return (def && sports.find((s) => s.sport === def)) || sports[0];
    },

    selectHrrSport(sport) {
      this.hrrTrendSport = sport;
      this.$nextTick(() => requestAnimationFrame(() => this.drawHrrTrendChart(false)));
    },

    hrrTrendBadgeLabel(summary) {
      if (!summary || !summary.trend) return 'Building baseline';
      if (summary.trend === 'improving') return 'Faster';
      if (summary.trend === 'slower') return 'Slower';
      return 'Steady';
    },

    hrrTrendBadgeStyle(summary) {
      if (!summary || !summary.trend) {
        return 'background:rgba(148,163,184,0.16);color:var(--text-muted);';
      }
      if (summary.trend === 'improving') {
        return 'background:rgba(45,212,143,0.16);color:var(--success);';
      }
      if (summary.trend === 'slower') {
        return 'background:rgba(245,185,66,0.16);color:var(--warning);';
      }
      return 'background:rgba(148,163,184,0.16);color:var(--text-muted);';
    },

    hrrTrendDeltaText(summary) {
      if (!summary || summary.delta_bpm === null || summary.delta_bpm === undefined || !summary.trend) {
        return '';
      }
      const sign = summary.delta_bpm > 0 ? '+' : summary.delta_bpm < 0 ? '−' : '±';
      return ` (${sign}${Math.abs(summary.delta_bpm)} bpm vs usual)`;
    },

    drawHrrTrendChart(animate = true, retried = false) {
      if (_charts.hrrTrend) {
        _charts.hrrTrend.destroy();
        _charts.hrrTrend = null;
      }
      if (this.tab !== 'insights' || !window.Chart) return;
      const entry = this.selectedHrrSport();
      if (!entry || !Array.isArray(entry.points) || entry.points.length < 2) return;
      const canvas = this.$refs.hrrTrendCanvas;
      if (!canvas) return;
      const box = canvas.closest('.hrr-trend-chart-wrap');
      if (!box || getComputedStyle(box).display === 'none') return;
      if (canvas.getBoundingClientRect().width === 0) {
        if (!retried) requestAnimationFrame(() => this.drawHrrTrendChart(animate, true));
        return;
      }
      const trend = entry.summary && entry.summary.trend;
      const accentVar = trend === 'improving' ? '--success' : trend === 'slower' ? '--warning' : '--primary';
      const accent = cssVar(accentVar);
      const textMuted = cssVar('--text-muted');
      const borderCol = cssVar('--border');
      const cardBg = cssVar('--card');
      const labels = entry.points.map((p) => this.formatShortDate(p.date_iso));
      const rawVals = entry.points.map((p) => p.hrr_2m_bpm);
      const rollVals = entry.points.map((p) => p.rolling_2m_bpm);
      const minVal = Math.max(0, Math.floor((Math.min(...rawVals) - 4) / 5) * 5);
      const maxVal = Math.ceil((Math.max(...rawVals) + 4) / 5) * 5;

      const datasets = [
        {
          label: 'Session',
          data: rawVals,
          showLine: false,
          pointRadius: 4.5,
          pointHoverRadius: 6.5,
          pointBackgroundColor: accent,
          pointBorderColor: cardBg,
          pointBorderWidth: 1.5,
          order: 2,
        },
      ];
      if (entry.points.length >= 3) {
        datasets.push({
          label: 'Trend',
          data: rollVals,
          borderColor: accent,
          backgroundColor: 'transparent',
          borderWidth: 2.2,
          cubicInterpolationMode: 'monotone',
          tension: 0.35,
          pointRadius: 0,
          pointHoverRadius: 0,
          order: 1,
        });
      }

      const ctx = canvas.getContext('2d');
      _charts.hrrTrend = new window.Chart(ctx, {
        type: 'line',
        data: { labels, datasets },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: animate ? { duration: 250 } : false,
          interaction: { mode: 'index', intersect: false },
          plugins: {
            legend: { display: false },
            tooltip: {
              displayColors: false,
              filter: (item) => item.datasetIndex === 0,
              callbacks: {
                title: (items) => (items.length ? `${labels[items[0].dataIndex]} · ${entry.label}` : ''),
                label: (item) => {
                  const pt = entry.points[item.dataIndex];
                  const fromTxt = pt && pt.hr_end !== null && pt.hr_end !== undefined ? ` (from ${pt.hr_end} bpm)` : '';
                  return `${item.raw} bpm drop${fromTxt}`;
                },
              },
            },
          },
          scales: {
            x: {
              grid: { display: false },
              ticks: { color: cssVar('--text-body'), maxTicksLimit: 6, font: { size: 12, weight: '600' } },
            },
            y: {
              min: minVal,
              max: maxVal,
              grid: { color: borderCol },
              ticks: {
                color: cssVar('--text-body'),
                maxTicksLimit: 4,
                font: { size: 12, weight: '600' },
                callback: (v) => `−${v}`,
              },
            },
          },
        },
      });
    },

    yearLlmConfigured() {
      return Boolean((this.yearReview && this.yearReview.llm_configured) || this.yearLlmFlag);
    },

    isYearDomainUnavailable(domain) {
      const cov = this.yearReview && this.yearReview.stats && this.yearReview.stats.coverage;
      const list = cov && Array.isArray(cov.unavailable_domains) ? cov.unavailable_domains : [];
      return list.includes(domain);
    },

    async loadYearReviews(forceReload = false) {
      this.yearError = '';
      try {
        const resp = await fetch('/api/year-reviews', { cache: 'no-store' });
        if (!resp.ok) {
          this.yearError = `Failed to load years (HTTP ${resp.status}).`;
          return;
        }
        const data = await resp.json();
        this.yearAvailableYears = Array.isArray(data.years) ? data.years : [];
        this.yearSummaries = data.summaries || {};
        this.yearLlmFlag = Boolean(data.llm_configured);
        const target = (this.selectedYear && this.yearAvailableYears.includes(this.selectedYear))
          ? this.selectedYear
          : data.default_year;
        if (target !== null && target !== undefined) {
          if (forceReload || !this.yearReview || this.yearReview.year !== target) {
            await this.selectYear(target);
          } else {
            this.$nextTick(() => requestAnimationFrame(() => this.drawYearCharts(false)));
          }
        }
      } catch (err) {
        this.yearError = `Failed to load years: ${err.message}`;
      }
    },

    async selectYear(year) {
      this.selectedYear = year;
      this.yearSelectedCell = null;
      this.yearDiagOpen = false;
      this.yearTakeawaysOpen = false;
      this.yearChaptersOpen = false;
      this.yearLoading = true;
      this.yearError = '';
      try {
        const resp = await fetch(`/api/year-review?year=${year}`, { cache: 'no-store' });
        if (!resp.ok) {
          this.yearError = `Failed to load ${year} review (HTTP ${resp.status}).`;
          return;
        }
        this.yearReview = await resp.json();
        this._syncYearMetricSelection();
        this.$nextTick(() => requestAnimationFrame(() => this.drawYearCharts(false)));
      } catch (err) {
        this.yearError = `Failed to load ${year} review: ${err.message}`;
      } finally {
        this.yearLoading = false;
      }
    },

    async recalculateYear() {
      if (!this.selectedYear || this.yearRecalculating) return;
      this.yearRecalculating = true;
      this.yearError = '';
      try {
        const resp = await fetch(`/api/year-review/recalculate?year=${this.selectedYear}`, { method: 'POST' });
        const body = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          this.yearError = body.detail || `Recalculate failed (HTTP ${resp.status}).`;
          return;
        }
        this.yearReview = body;
        this._syncYearMetricSelection();
        this.$nextTick(() => requestAnimationFrame(() => this.drawYearCharts(false)));
      } catch (err) {
        this.yearError = `Recalculate failed: ${err.message}`;
      } finally {
        this.yearRecalculating = false;
      }
    },

    async generateYearAi() {
      if (!this.selectedYear || this.yearGeneratingAi) return;
      this.yearGeneratingAi = true;
      this.yearError = '';
      try {
        const resp = await fetch(`/api/year-review/ai?year=${this.selectedYear}`, { method: 'POST' });
        const body = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          this.yearError = body.detail || `AI review failed (HTTP ${resp.status}).`;
          return;
        }
        this.yearReview = body;
      } catch (err) {
        this.yearError = `AI review failed: ${err.message}`;
      } finally {
        this.yearGeneratingAi = false;
      }
    },

    _syncYearMetricSelection() {
      const avail = this.yearAvailableMetrics();
      if (avail.length && !avail.some((m) => m.key === this.yearMetric)) {
        this.yearMetric = avail[0].key;
      }
      if (this.yearHeatmapMode === 'sleep' && this.isYearDomainUnavailable('sleep')) {
        this.yearHeatmapMode = 'load';
      }
      if (this.yearHeatmapMode === 'bb' && this.isYearDomainUnavailable('body_battery')) {
        this.yearHeatmapMode = 'load';
      }
    },

    yearCoverageBadge() {
      const cov = this.yearReview && this.yearReview.stats && this.yearReview.stats.coverage;
      if (!cov) return '';
      const isYtd = Boolean(
        cov.is_ytd || (cov.calendar_days_elapsed && cov.calendar_days_total && cov.calendar_days_elapsed < cov.calendar_days_total),
      );
      const denom = isYtd
        ? Number(cov.calendar_days_elapsed || 0)
        : Number(cov.calendar_days_total || cov.calendar_days_elapsed || 0);
      const days = Number(cov.days_with_data || 0);
      const pct = denom > 0
        ? (days >= denom ? 100 : Math.min(99.9, Math.round((days / denom) * 1000) / 10))
        : 0;
      const pctStr = pct === 100 || Number.isInteger(pct) ? String(pct) : pct.toFixed(1);
      if (isYtd) {
        return `YTD · ${days} / ${denom} elapsed days · ${pctStr}%`;
      }
      return `${days} / ${denom} days · ${pctStr}%`;
    },

    yearStaleAiText() {
      const meta = this.yearReview && this.yearReview.ai_meta;
      const cov = this.yearReview && this.yearReview.stats && this.yearReview.stats.coverage;
      if (meta && meta.coverage_days !== null && meta.coverage_days !== undefined && cov) {
        return `AI review based on ${meta.coverage_days}d · live stats: ${cov.days_with_data}d`;
      }
      return 'Stats updated since last AI review.';
    },

    yearBlindSpotBullets() {
      const bs = this.yearReview && this.yearReview.ai_review ? this.yearReview.ai_review.blind_spot : null;
      if (Array.isArray(bs)) return bs.filter(Boolean);
      if (typeof bs === 'string' && bs.trim()) return [bs.trim()];
      return [];
    },

    yearCoverageStyle() {
      const cov = this.yearReview && this.yearReview.stats && this.yearReview.stats.coverage;
      if (!cov) return '';
      if (cov.is_partial) return 'background:rgba(245,185,66,0.16);color:var(--warning);';
      return 'background:rgba(45,212,143,0.16);color:var(--success);';
    },

    yearCoverageSubtext() {
      const cov = this.yearReview && this.yearReview.stats && this.yearReview.stats.coverage;
      if (!cov) return '';
      const span = (cov.first_date && cov.last_date) ? `${cov.first_date} → ${cov.last_date}` : 'No days synced yet';
      return `${span} · ${cov.training_count} workouts · ${cov.active_months} mo`;
    },

    scrollToSection(id) {
      const el = document.getElementById(id);
      if (el && typeof el.scrollIntoView === 'function') {
        el.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    },

    fmtYearAiMeta() {
      const m = this.yearReview && this.yearReview.ai_meta;
      if (!m || !m.generated_at) return '';
      const parts = [this.formatShortDate(m.generated_at)];
      const cov = this.yearReview && this.yearReview.stats && this.yearReview.stats.coverage;
      if (this.yearReview && this.yearReview.stale_ai && m.coverage_days !== null && cov) {
        parts.push(`based on ${m.coverage_days}d (live: ${cov.days_with_data}d)`);
      }
      return parts.join(' · ');
    },

    fmtYearAiDiagnostics() {
      const m = this.yearReview && this.yearReview.ai_meta;
      if (!m) return '';
      const parts = [];
      if (m.model) parts.push(`Model: ${m.model}`);
      if (m.input_tokens !== null && m.input_tokens !== undefined) {
        parts.push(`Tokens: ${m.input_tokens}/${m.output_tokens ?? '—'}`);
      }
      if (m.cost_usd !== null && m.cost_usd !== undefined) {
        parts.push(`Cost: $${Number(m.cost_usd).toFixed(4)}`);
      }
      if (m.latency_ms !== null && m.latency_ms !== undefined) {
        parts.push(`Latency: ${m.latency_ms}ms`);
      }
      return parts.join(' · ');
    },

    yearStoryHighlights() {
      const ai = this.yearReview && this.yearReview.ai_review;
      if (!ai) return [];
      const out = [];
      if (Array.isArray(ai.what_worked) && ai.what_worked.length > 0) {
        out.push({ key: 'worked', label: 'Worked', color: 'var(--success)', text: ai.what_worked[0] });
      }
      const bs = this.yearBlindSpotBullets();
      if (bs.length > 0) {
        out.push({ key: 'watch', label: 'Watch', color: 'var(--warning)', text: bs[0] });
      }
      if (Array.isArray(ai.next_year_focus) && ai.next_year_focus.length > 0) {
        out.push({ key: 'focus', label: 'Focus', color: 'var(--primary)', text: ai.next_year_focus[0] });
      }
      return out;
    },

    metricTooltip(key) {
      return METRIC_TOOLTIPS[String(key || '').toLowerCase()] || '';
    },

    driverMetricLabel(metric) {
      const map = {
        sleep_debt: 'Sleep debt',
        acwr: 'Load Ratio',
        hrv: 'HRV',
        stress: 'Stress',
        vitals: 'Vitals',
        steps: 'Steps',
        load: 'Training load',
        sleep: 'Sleep',
        general: 'Overview',
      };
      const k = String(metric || '').trim().toLowerCase();
      return map[k] || (k ? k.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase()) : 'Overview');
    },

    yearKpiItems() {
      const stats = this.yearReview && this.yearReview.stats;
      if (!stats) return [];
      const cov = stats.coverage || {};
      const monthly = (stats.trajectory && Array.isArray(stats.trajectory.monthly))
        ? stats.trajectory.monthly.filter((m) => (m.days || 0) > 0)
        : [];
      const avgField = (key) => {
        const vals = monthly.map((m) => m[key]).filter((v) => v !== null && v !== undefined && Number.isFinite(Number(v))).map(Number);
        return vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null;
      };
      const items = [];
      const bySport = (stats.sports && Array.isArray(stats.sports.by_sport)) ? stats.sports.by_sport : [];
      const totalHours = bySport.reduce((acc, sp) => acc + (Number(sp.hours) || 0), 0);
      items.push({
        label: 'Workouts',
        value: String(cov.training_count || 0),
        sub: totalHours > 0 ? this.fmtYearDuration(totalHours) + ' total' : `${cov.active_months || 0} active months`,
      });
      const stepsAvg = avgField('steps_avg');
      if (stepsAvg !== null) {
        items.push({
          label: 'Avg Steps / day',
          value: Math.round(stepsAvg).toLocaleString(),
          sub: `${cov.days_with_data || 0} tracked days`,
        });
      }
      const sleepMed = !this.isYearDomainUnavailable('sleep')
        ? (avgField('sleep_hours_median') ?? avgField('sleep_hours_avg'))
        : null;
      if (sleepMed !== null) {
        items.push({
          label: 'Median Sleep',
          value: `${sleepMed.toFixed(1)}h`,
          sub: 'per tracked night',
        });
      } else {
        const stressAvg = avgField('stress_avg');
        if (stressAvg !== null) {
          items.push({
            label: 'Avg Stress',
            value: String(Math.round(stressAvg)),
            sub: '0–100 scale',
          });
        }
      }
      const habits = (stats.patterns && stats.patterns.consistency && Array.isArray(stats.patterns.consistency.habits))
        ? stats.patterns.consistency.habits
        : [];
      const wkHabit = habits.find((h) => h.key === 'weekly_training_pct');
      if (wkHabit) {
        items.push({
          label: 'Active Weeks',
          value: `${wkHabit.pct}%`,
          sub: wkHabit.hits !== undefined && wkHabit.total !== undefined
            ? `${wkHabit.hits}/${wkHabit.total} weeks`
            : 'with ≥1 workout',
        });
      } else if (cov.active_months) {
        items.push({
          label: 'Active Months',
          value: String(cov.active_months),
          sub: 'with synced data',
        });
      }
      return items.slice(0, 4);
    },

    yearAvailableMetrics() {
      const monthly = this.yearReview && this.yearReview.stats && this.yearReview.stats.trajectory
        ? (this.yearReview.stats.trajectory.monthly || [])
        : [];
      const defs = [
        { key: 'rhr', field: 'rhr_median', label: 'Resting HR', unit: 'bpm', colorVar: '--c-rhr' },
        { key: 'hrv', field: 'hrv_median', label: 'HRV', unit: 'ms', colorVar: '--c-hrv' },
        { key: 'sleep', field: 'sleep_hours_median', label: 'Sleep', unit: 'hours', colorVar: '--c-sleep' },
        { key: 'weight', field: 'weight_kg_avg', label: 'Weight', unit: 'kg', colorVar: '--c-weight' },
        { key: 'vo2_max', field: 'vo2_max_latest', label: 'VO2 max', unit: 'ml/kg/min', colorVar: '--success' },
        { key: 'hrr', field: 'hrr_2m_median', label: 'HR Recovery', unit: 'bpm', colorVar: '--primary' },
      ];
      return defs.filter((d) => monthly.some((m) => m[d.field] !== null && m[d.field] !== undefined));
    },

    selectYearMetric(key) {
      this.yearMetric = key;
      this.$nextTick(() => requestAnimationFrame(() => this.drawYearTrajectoryChart(false)));
    },

    yearShifts() {
      const traj = this.yearReview && this.yearReview.stats && this.yearReview.stats.trajectory;
      return traj && Array.isArray(traj.shifts) ? traj.shifts : [];
    },

    yearShiftDeltaStyle(sh) {
      if (sh.direction === 'improving') return 'color:var(--success);font-weight:700;';
      if (sh.direction === 'declining') return 'color:var(--error);font-weight:700;';
      return 'color:var(--text-muted);font-weight:600;';
    },

    yearShiftBaseText(sh) {
      const decimals = (sh.metric === 'sleep' || sh.metric === 'weight' || sh.metric === 'vo2_max') ? 1 : 0;
      const fmtNum = (v) => (decimals > 0 ? Number(v).toFixed(decimals) : String(Math.round(Number(v))));
      const u = sh.unit ? ` ${sh.unit}` : '';
      return `${sh.label}: ${fmtNum(sh.start)} → ${fmtNum(sh.end)}${u} `;
    },

    yearShiftDeltaText(sh) {
      const decimals = (sh.metric === 'sleep' || sh.metric === 'weight' || sh.metric === 'vo2_max') ? 1 : 0;
      const fmtNum = (v) => (decimals > 0 ? Number(v).toFixed(decimals) : String(Math.round(Number(v))));
      const sign = sh.delta > 0 ? '+' : sh.delta < 0 ? '−' : '±';
      return `(${sign}${fmtNum(Math.abs(sh.delta))})`;
    },

    yearHeatmapWeekCount() {
      const hm = this.yearReview && this.yearReview.stats && this.yearReview.stats.heatmap;
      if (!Array.isArray(hm) || !hm.length) return 52;
      const leadBlanks = hm[0].w || 0;
      return Math.ceil((leadBlanks + hm.length) / 7);
    },

    yearHeatmapMonthsGridStyle() {
      return { gridTemplateColumns: `repeat(${this.yearHeatmapWeekCount()}, var(--hm-cell))` };
    },

    yearHeatmapLegend() {
      const mode = this.yearHeatmapMode || 'load';
      if (mode === 'sleep') {
        return [
          { lvl: 0, label: 'No data' },
          { lvl: 1, label: '<6h' },
          { lvl: 2, label: '6–7h' },
          { lvl: 3, label: '7–8h' },
          { lvl: 4, label: '8h+' },
        ];
      }
      if (mode === 'bb') {
        return [
          { lvl: 0, label: 'No data' },
          { lvl: 1, label: '<50' },
          { lvl: 2, label: '50–69' },
          { lvl: 3, label: '70–84' },
          { lvl: 4, label: '85+' },
        ];
      }
      return [
        { lvl: 0, label: 'Rest' },
        { lvl: 1, label: 'Light' },
        { lvl: 2, label: 'Mod' },
        { lvl: 3, label: 'Hard' },
        { lvl: 4, label: 'Peak' },
      ];
    },

    yearHeatmapMonths() {
      const hm = this.yearReview && this.yearReview.stats && this.yearReview.stats.heatmap;
      if (!Array.isArray(hm) || !hm.length) return [];
      const names = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
      const leadBlanks = hm[0].w || 0;
      const seen = new Set();
      const out = [];
      for (let i = 0; i < hm.length; i += 1) {
        const m = hm[i].m;
        if (seen.has(m)) continue;
        seen.add(m);
        const col = Math.floor((leadBlanks + i) / 7) + 1;
        out.push({ label: names[m - 1] || '', col });
      }
      return out;
    },

    yearHeatmapDescription() {
      const mode = this.yearHeatmapMode || 'load';
      if (mode === 'sleep') {
        return 'Each square = 1 day. Levels show total sleep duration (<6h, 6–7h, 7–8h, 8h+).';
      }
      if (mode === 'bb') {
        return 'Each square = 1 day. Levels show daily morning Body Battery peak (<50, 50–69, 70–84, 85+).';
      }
      return 'Each square = 1 day. Intensity levels use quartiles of your active training-load days.';
    },

    selectHeatmapCell(cell) {
      if (!cell || !cell.date) return;
      this.yearSelectedCell = { date: cell.date, text: cell.valText };
    },

    yearHeatmapCells() {
      const hm = this.yearReview && this.yearReview.stats && this.yearReview.stats.heatmap;
      if (!Array.isArray(hm) || !hm.length) return [];
      const mode = this.yearHeatmapMode || 'load';
      const leadBlanks = hm[0].w || 0;
      const cells = [];
      for (let i = 0; i < leadBlanks; i += 1) {
        cells.push({ key: `blank-${i}`, cls: 'is-blank', style: '', title: '', date: null, valText: '' });
      }
      for (const d of hm) {
        const lvl = mode === 'sleep' ? d.sleep_lvl : mode === 'bb' ? d.bb_lvl : d.load_lvl;
        let valText = 'No data';
        if (mode === 'sleep' && d.sleep_h !== null && d.sleep_h !== undefined) {
          valText = `${d.sleep_h}h sleep`;
        } else if (mode === 'bb' && d.bb !== null && d.bb !== undefined) {
          valText = `Body Battery high ${d.bb}`;
        } else if (mode === 'load' && d.load !== null && d.load !== undefined) {
          valText = `Load ${Math.round(Number(d.load)).toLocaleString()}`;
        }
        cells.push({
          key: d.d,
          cls: `lvl-${lvl || 0}`,
          style: '',
          title: `${d.d}: ${valText}`,
          date: d.d,
          valText,
        });
      }
      return cells;
    },

    yearSeasonTiles() {
      const s = this.yearReview && this.yearReview.stats && this.yearReview.stats.seasons;
      if (!s) return [];
      const tiles = [];
      if (s.best_month) {
        tiles.push({
          label: 'Best Recovery Month',
          value: s.best_month.label,
          sub: s.best_month.reason,
          tooltip: 'Ranked by highest combined Body Battery, sleep, HRV, and lowest stress.',
        });
      }
      if (s.most_active_month) {
        const parts = [`${s.most_active_month.workouts} workouts`];
        if ((s.most_active_month.load || 0) > 0) {
          parts.push(`load ${Math.round(s.most_active_month.load).toLocaleString()}`);
        } else if (s.most_active_month.steps_avg) {
          parts.push(`${Number(s.most_active_month.steps_avg).toLocaleString()} steps/day`);
        }
        tiles.push({
          label: 'Most Active Month',
          value: s.most_active_month.label,
          sub: parts.join(' · '),
          tooltip: 'Ranked by highest monthly training load and workout count.',
        });
      }
      if (s.toughest_month) {
        tiles.push({
          label: 'Toughest Month',
          value: s.toughest_month.label,
          sub: s.toughest_month.reason,
          tooltip: 'Ranked by highest stress and lowest recovery balance.',
        });
      }
      if (s.longest_workout_week_streak > 0 || s.longest_step_goal_streak > 0) {
        const hasWk = s.longest_workout_week_streak > 0;
        tiles.push({
          label: 'Longest Streak',
          value: hasWk
            ? `${s.longest_workout_week_streak} ${s.longest_workout_week_streak === 1 ? 'week' : 'weeks'}`
            : `${s.longest_step_goal_streak} ${s.longest_step_goal_streak === 1 ? 'day' : 'days'}`,
          sub: s.longest_step_goal_streak > 0
            ? `Step goal best: ${s.longest_step_goal_streak} days`
            : `Longest rest gap: ${s.longest_rest_gap_days} days`,
          tooltip: hasWk ? 'Consecutive ISO weeks with at least one logged workout.' : 'Consecutive days meeting your daily step goal.',
        });
      }
      return tiles;
    },

    yearWeekdayRows() {
      const we = this.yearReview && this.yearReview.stats && this.yearReview.stats.patterns
        ? this.yearReview.stats.patterns.weekday_vs_weekend
        : null;
      if (!we) return [];
      const rows = [];
      if (we.weekday.steps_avg !== null || we.weekend.steps_avg !== null) {
        const wdV = we.weekday.steps_avg;
        const weV = we.weekend.steps_avg;
        const notable = wdV !== null && weV !== null && Math.min(wdV, weV) > 0
          && (Math.abs(weV - wdV) / Math.max(wdV, weV)) >= 0.1;
        rows.push({
          label: 'Avg steps',
          wd: wdV !== null ? wdV.toLocaleString() : '—',
          we: weV !== null ? weV.toLocaleString() : '—',
          wdBold: notable && wdV > weV,
          weBold: notable && weV > wdV,
        });
      }
      const wdSleep = we.weekday.sleep_hours_median ?? we.weekday.sleep_hours_avg;
      const weSleep = we.weekend.sleep_hours_median ?? we.weekend.sleep_hours_avg;
      if (wdSleep !== null && wdSleep !== undefined || weSleep !== null && weSleep !== undefined) {
        const wdV = wdSleep ?? null;
        const weV = weSleep ?? null;
        const notable = wdV !== null && weV !== null && Math.abs(weV - wdV) >= 0.4;
        rows.push({
          label: 'Median sleep',
          wd: wdV !== null ? `${wdV.toFixed(1)}h` : '—',
          we: weV !== null ? `${weV.toFixed(1)}h` : '—',
          wdBold: notable && wdV > weV,
          weBold: notable && weV > wdV,
        });
      }
      if (we.weekday.stress_avg !== null || we.weekend.stress_avg !== null) {
        const wdV = we.weekday.stress_avg;
        const weV = we.weekend.stress_avg;
        const notable = wdV !== null && weV !== null && Math.abs(weV - wdV) >= 3;
        rows.push({
          label: 'Avg stress',
          wd: wdV !== null ? `${wdV}` : '—',
          we: weV !== null ? `${weV}` : '—',
          wdBold: notable && wdV < weV,
          weBold: notable && weV < wdV,
        });
      }
      const hasPct = we.weekday.workout_day_pct !== undefined && we.weekend.workout_day_pct !== undefined;
      const wdPctNum = hasPct ? Number(we.weekday.workout_day_pct) : null;
      const wePctNum = hasPct ? Number(we.weekend.workout_day_pct) : null;
      const wdPct = hasPct ? `${wdPctNum}%` : `${Number(we.weekday.workouts_per_week).toFixed(1)}/wk`;
      const wePct = hasPct ? `${wePctNum}%` : `${Number(we.weekend.workouts_per_week).toFixed(1)}/wk`;
      const notableWk = hasPct && Math.abs(wePctNum - wdPctNum) >= 10;
      rows.push({
        label: 'Workout days',
        wd: wdPct,
        we: wePct,
        wdBold: notableWk && wdPctNum > wePctNum,
        weBold: notableWk && wePctNum > wdPctNum,
      });
      return rows;
    },

    fmtYearHabitValue(hb) {
      if (!hb) return '';
      if (hb.hits !== undefined && hb.hits !== null && hb.total !== undefined && hb.total !== null) {
        return `${hb.pct}% (${hb.hits}/${hb.total})`;
      }
      return `${hb.pct}%`;
    },

    yearPostHardChips() {
      const ph = this.yearReview && this.yearReview.stats && this.yearReview.stats.patterns
        ? this.yearReview.stats.patterns.post_hard_workout
        : null;
      if (!ph) return [];
      const chips = [];
      if (ph.hrv_delta !== null && ph.hrv_delta !== undefined) {
        const hrvStyle = ph.hrv_delta >= 2
          ? 'background:rgba(45,212,143,0.14);color:var(--success);'
          : (ph.hrv_delta <= -2
            ? 'background:rgba(245,185,66,0.14);color:var(--warning);'
            : 'background:rgba(148,163,184,0.14);color:var(--text-muted);');
        chips.push({
          label: 'HRV',
          text: `HRV ${ph.hrv_delta >= 0 ? '+' : '−'}${Math.abs(ph.hrv_delta)} ms`,
          style: hrvStyle,
        });
      }
      if (ph.rhr_delta !== null && ph.rhr_delta !== undefined) {
        const rhrStyle = ph.rhr_delta <= -1
          ? 'background:rgba(45,212,143,0.14);color:var(--success);'
          : (ph.rhr_delta >= 1
            ? 'background:rgba(245,185,66,0.14);color:var(--warning);'
            : 'background:rgba(148,163,184,0.14);color:var(--text-muted);');
        chips.push({
          label: 'Resting HR',
          text: `Resting HR ${ph.rhr_delta >= 0 ? '+' : '−'}${Math.abs(ph.rhr_delta)} bpm`,
          style: rhrStyle,
        });
      }
      if (ph.sleep_delta_min !== null && ph.sleep_delta_min !== undefined) {
        const slStyle = ph.sleep_delta_min <= -15
          ? 'background:rgba(245,185,66,0.14);color:var(--warning);'
          : (ph.sleep_delta_min >= 15
            ? 'background:rgba(45,212,143,0.14);color:var(--success);'
            : 'background:rgba(148,163,184,0.14);color:var(--text-muted);');
        chips.push({
          label: 'Sleep',
          text: `Sleep ${ph.sleep_delta_min >= 0 ? '+' : '−'}${Math.abs(ph.sleep_delta_min)}m`,
          style: slStyle,
        });
      }
      if (ph.bb_delta !== null && ph.bb_delta !== undefined) {
        const bbStyle = ph.bb_delta >= 3
          ? 'background:rgba(45,212,143,0.14);color:var(--success);'
          : (ph.bb_delta <= -3
            ? 'background:rgba(245,185,66,0.14);color:var(--warning);'
            : 'background:rgba(148,163,184,0.14);color:var(--text-muted);');
        chips.push({
          label: 'Body Battery',
          text: `Body Battery ${ph.bb_delta >= 0 ? '+' : '−'}${Math.abs(ph.bb_delta)}`,
          style: bbStyle,
        });
      }
      return chips;
    },

    yearPostHardSubtitle() {
      const ph = this.yearReview && this.yearReview.stats && this.yearReview.stats.patterns
        ? this.yearReview.stats.patterns.post_hard_workout
        : null;
      if (!ph) return '';
      const thr = ph.hard_threshold_load ? Math.round(ph.hard_threshold_load) : 50;
      return `Next-day averages after hard days (load ≥ ${thr}, n=${ph.hard_days}) vs other days (n=${ph.baseline_days}). Observational correlation — does not prove causation.`;
    },

    yearPrimarySports() {
      const all = this.yearReview && this.yearReview.stats && this.yearReview.stats.sports
        ? (this.yearReview.stats.sports.by_sport || [])
        : [];
      const threePlus = all.filter((sp) => (sp.sessions || 0) >= 3);
      if (threePlus.length >= 2) return threePlus;
      const twoPlus = all.filter((sp) => (sp.sessions || 0) >= 2);
      return twoPlus.length > 0 ? twoPlus : all;
    },

    yearSingleSportsLabel() {
      const all = this.yearReview && this.yearReview.stats && this.yearReview.stats.sports
        ? (this.yearReview.stats.sports.by_sport || [])
        : [];
      const primarySet = new Set(this.yearPrimarySports().map((sp) => sp.sport));
      const rest = all.filter((sp) => !primarySet.has(sp.sport));
      if (!rest.length) return '';
      return `Also logged: ${rest.map((s) => `${s.label} (${s.sessions})`).join(', ')}`;
    },

    fmtYearDuration(hours) {
      const h = Number(hours) || 0;
      if (h > 0 && h < 1) {
        return `${Math.max(1, Math.round(h * 60))}m`;
      }
      return `${h.toFixed(1).replace(/\.0$/, '')}h`;
    },

    fmtYearSportHrr(sp) {
      const h = sp && sp.hrr_summary;
      if (!h || !h.trend) return '';
      const val = h.recent_median_2m_bpm !== undefined && h.recent_median_2m_bpm !== null
        ? h.recent_median_2m_bpm
        : h.avg_2m_bpm;
      return `HR Recovery: ${val} bpm · ${this.hrrTrendBadgeLabel(h)}`;
    },

    yearHasMonthlyMix() {
      const mix = this.yearReview && this.yearReview.stats && this.yearReview.stats.sports
        ? (this.yearReview.stats.sports.monthly_mix || [])
        : [];
      return mix.some((m) => (m.easy_min || 0) + (m.hard_min || 0) > 0);
    },

    fmtYearSportStats(sp) {
      const parts = [
        `${sp.sessions} ${sp.sessions === 1 ? 'session' : 'sessions'}`,
        this.fmtYearDuration(sp.hours),
      ];
      if (sp.distance_km > 0) parts.push(`${Number(sp.distance_km).toLocaleString()} km`);
      if (sp.elevation_m > 0) parts.push(`${Number(sp.elevation_m).toLocaleString()} m elev`);
      return parts.join(' · ');
    },

    drawYearCharts(animate = true) {
      this.drawYearTrajectoryChart(animate);
      this.drawYearSportsChart(animate);
    },

    drawYearTrajectoryChart(animate = true) {
      if (_charts.yearTrajectory) {
        _charts.yearTrajectory.destroy();
        _charts.yearTrajectory = null;
      }
      if (this.tab !== 'year' || !window.Chart || !this.yearReview) return;
      const canvas = this.$refs.yearTrajectoryCanvas;
      if (!canvas || canvas.getBoundingClientRect().width === 0) return;
      const meta = this.yearAvailableMetrics().find((m) => m.key === this.yearMetric);
      if (!meta) return;
      const monthly = this.yearReview.stats.trajectory.monthly || [];
      const labels = monthly.map((m) => m.label);
      const values = monthly.map((m) => m[meta.field]);
      const accent = cssVar(meta.colorVar || '--primary');
      const textMuted = cssVar('--text-muted');
      const borderCol = cssVar('--border');
      const cardBg = cssVar('--card');

      _charts.yearTrajectory = new window.Chart(canvas.getContext('2d'), {
        type: 'line',
        data: {
          labels,
          datasets: [{
            label: meta.label,
            data: values,
            borderColor: accent,
            backgroundColor: 'transparent',
            borderWidth: 2.5,
            pointRadius: 4,
            pointHoverRadius: 6,
            pointBackgroundColor: accent,
            pointBorderColor: cardBg,
            pointBorderWidth: 1.5,
            spanGaps: true,
            cubicInterpolationMode: 'monotone',
            tension: 0.3,
            segment: {
              borderDash: (ctx) => (ctx.p0.skip || ctx.p1.skip ? [4, 4] : undefined),
            },
          }],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: animate ? { duration: 250 } : false,
          interaction: { mode: 'index', intersect: false },
          plugins: {
            legend: { display: false },
            tooltip: {
              displayColors: false,
              callbacks: {
                title: (items) => (items.length ? `${labels[items[0].dataIndex]} ${this.selectedYear || ''}`.trim() : ''),
                label: (item) => `${meta.label}: ${item.raw}${meta.unit ? ' ' + meta.unit : ''}`,
              },
            },
          },
          scales: {
            x: { grid: { display: false }, ticks: { color: cssVar('--text-body'), font: { size: 12, weight: '600' } } },
            y: {
              grid: { color: borderCol },
              ticks: { color: cssVar('--text-body'), maxTicksLimit: 5, font: { size: 12, weight: '600' } },
              title: meta.unit
                ? { display: true, text: meta.unit, color: textMuted, font: { size: 11 } }
                : { display: false },
            },
          },
        },
      });
    },

    drawYearSportsChart(animate = true) {
      if (_charts.yearSports) {
        _charts.yearSports.destroy();
        _charts.yearSports = null;
      }
      if (this.tab !== 'year' || !window.Chart || !this.yearReview || !this.yearHasMonthlyMix()) return;
      const canvas = this.$refs.yearSportsCanvas;
      if (!canvas || canvas.getBoundingClientRect().width === 0) return;
      const mix = this.yearReview.stats.sports.monthly_mix || [];
      const textMuted = cssVar('--text-muted');
      const borderCol = cssVar('--border');

      _charts.yearSports = new window.Chart(canvas.getContext('2d'), {
        type: 'bar',
        data: {
          labels: mix.map((m) => m.label),
          datasets: [
            {
              label: 'Easy (Z1–Z2)',
              data: mix.map((m) => m.easy_min),
              backgroundColor: 'rgba(56, 189, 248, 0.85)',
              borderRadius: 4,
              stack: 'mix',
            },
            {
              label: 'Hard (Z3–Z5)',
              data: mix.map((m) => m.hard_min),
              backgroundColor: 'rgba(167, 139, 250, 0.85)',
              borderRadius: 4,
              stack: 'mix',
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: animate ? { duration: 250 } : false,
          plugins: {
            legend: { display: true, labels: { color: textMuted, boxWidth: 10, font: { size: 11 } } },
            tooltip: {
              callbacks: {
                label: (item) => `${item.dataset.label}: ${item.raw} min`,
              },
            },
          },
          scales: {
            x: { stacked: true, grid: { display: false }, ticks: { color: cssVar('--text-body'), font: { size: 12, weight: '600' } } },
            y: {
              stacked: true,
              grid: { color: borderCol },
              ticks: { color: cssVar('--text-body'), maxTicksLimit: 4, font: { size: 12, weight: '600' } },
              title: { display: true, text: 'Minutes', color: textMuted, font: { size: 11 } },
            },
          },
        },
      });
    },

    fmtHrrCompactParts(hrr) {
      if (!hrr || hrr.cooldown_detected) return { primary: '', secondary: [], sourceLabel: '' };
      const hasWatch2 = hrr.watch_hrr_2m_bpm !== null && hrr.watch_hrr_2m_bpm !== undefined;
      const has5 = hrr.hrr_5m_bpm !== null && hrr.hrr_5m_bpm !== undefined;
      const has2 = hrr.hrr_2m_bpm !== null && hrr.hrr_2m_bpm !== undefined;
      const primary = hasWatch2
        ? `Watch 2m drop: ${hrr.watch_hrr_2m_bpm} bpm`
        : (has5 ? `5m drop: ${hrr.hrr_5m_bpm} bpm` : (has2 ? `2m drop: ${hrr.hrr_2m_bpm} bpm` : ''));
      const sourceLabel = hasWatch2 ? 'Watch sensor' : '2m HR samples';
      const secondary = [];
      if (hasWatch2 && has5) secondary.push(`5m: ${hrr.hrr_5m_bpm} bpm`);
      else if (!hasWatch2 && has5 && has2) secondary.push(`2m: ${hrr.hrr_2m_bpm} bpm`);
      const thr = hrr.calm_threshold_bpm ? Math.round(Number(hrr.calm_threshold_bpm)) : 100;
      const calm = this.fmtHrrCalm(hrr);
      if (calm && calm !== '—') secondary.push(`Calm (<${thr}): ${calm}`);
      if (hrr.hr_end !== null && hrr.hr_end !== undefined) secondary.push(`End HR: ${hrr.hr_end} bpm`);
      return { primary, secondary, sourceLabel };
    },

    sportPersonalBests() {
      if (!this.activityFilter || this.activityFilter === 'All') return [];
      const norm = String(this.activityFilter).trim().toLowerCase();
      const map = {
        treadmill_running: 'running',
        trail_running: 'running',
        track_running: 'running',
        indoor_cycling: 'cycling',
        road_biking: 'cycling',
        mountain_biking: 'cycling',
        virtual_ride: 'cycling',
      };
      const sport = map[norm] || norm;
      const list = (this.activityPrs && this.activityPrs.by_sport && this.activityPrs.by_sport[sport]) || [];
      return list.map((item) => ({
        ...item,
        shortDate: item.date_iso ? this.formatShortDate(item.date_iso) : '',
      }));
    },

    formatShortDate(dateIso) {
      if (!dateIso) return '';
      const raw = String(dateIso).trim();
      const parsed = /^\d{4}-\d{2}-\d{2}$/.test(raw) ? new Date(`${raw}T00:00:00`) : new Date(raw);
      if (Number.isNaN(parsed.getTime())) return raw.slice(5, 10);
      const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
      return `${months[parsed.getMonth()]} ${parsed.getDate()}`;
    },

    async _loadHealthBuild() {
      try {
        const resp = await fetch('/health', { cache: 'no-store' });
        if (!resp.ok) return;
        const data = await resp.json();
        if (data && data.build_sha) this.buildSha = String(data.build_sha);
      } catch (_err) {
        // Non-fatal build badge fetch
      }
    },

    _detectUiVersion() {
      const el = document.querySelector('script[src*="/static/app.js?v="]');
      const src = el ? (el.getAttribute('src') || '') : '';
      const match = src.match(/[?&]v=([^&#]+)/);
      return match && match[1] ? `v${match[1]}` : 'dev';
    },

    buildLabel() {
      const ver = this._detectUiVersion();
      return this.buildSha ? `Build ${ver} · ${this.buildSha}` : `Build ${ver}`;
    },

    async setActivityRange(nextRange) {
      await this.loadActivities(false, nextRange);
    },

    activitiesSubtitle() {
      const key = String(this.activityRange || '90d');
      const label = key.startsWith('y:')
        ? key.slice(2)
        : (key === '365d' || key === 'all' ? 'Last 12m' : `Last ${key}`);
      const list = this.filteredActivities();
      const count = list.length;
      const noun = count === 1 ? 'activity' : 'activities';
      let line = `${label} · ${count} ${noun}`;
      const totalSec = list.reduce((acc, a) => acc + (Number(a.duration_s) > 0 ? Number(a.duration_s) : 0), 0);
      if (totalSec > 0) line += ` · ${this.fmtDuration(totalSec)}`;
      const totalDistM = list.reduce((acc, a) => acc + (Number(a.distance_m) > 0 ? Number(a.distance_m) : 0), 0);
      const totalElevM = list.reduce((acc, a) => acc + (Number(a.elevation_gain_m) > 0 ? Number(a.elevation_gain_m) : 0), 0);
      if (totalDistM >= 100) {
        line += ` · ${this.fmtDistance(totalDistM)}`;
      } else if (totalElevM > 0) {
        line += ` · +${Math.round(totalElevM)} m`;
      }
      return line;
    },

    activitiesEmptyMessage() {
      const key = String(this.activityRange || '90d');
      if (key.startsWith('y:')) return `No activities found in ${key.slice(2)}.`;
      if (key === '365d' || key === 'all') return 'No activities found in the last 12 months.';
      return `No activities found in the last ${key}.`;
    },

    async loadBriefs() {
      try {
        const resp = await fetch('/api/briefs?limit=30', { cache: 'no-store' });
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
      if (_charts.activityFit) {
        _charts.activityFit.destroy();
        _charts.activityFit = null;
      }
      const next = this.expandedActivityId === id ? null : id;
      this.expandedActivityId = next;
      if (next !== null) {
        const act = this.activities.find((item) => item.activity_id === next);
        if (act && (act.has_detail || act.has_fit)) {
          this.loadActivityDetails(next).then(() => {
            if (this.expandedActivityId === next) {
              this.$nextTick(() => this.drawActivityFitChart(next));
            }
          });
        }
      }
    },

    async fetchActivityFit(activityId) {
      const key = String(activityId);
      if (this.fitFetchingId) return;
      this.fitFetchingId = key;
      const nextErr = { ...this.fitErrors };
      delete nextErr[key];
      this.fitErrors = nextErr;
      try {
        const resp = await fetch(`/api/activities/${encodeURIComponent(key)}/fetch-fit`, { method: 'POST' });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          this.fitErrors = { ...this.fitErrors, [key]: data.detail || `FIT download failed (HTTP ${resp.status})` };
          return;
        }
        this.activityDetailsCache = { ...this.activityDetailsCache, [key]: data };
        this.activities = this.activities.map((item) => (
          String(item.activity_id) === key
            ? {
                ...item,
                has_detail: Boolean(data.has_detail || item.has_detail),
                has_fit: Boolean(data.has_fit),
                fit_status: data.fit_status || item.fit_status,
                detail_summary: data.detail || item.detail_summary,
              }
            : item
        ));
        if (String(this.expandedActivityId) === key && data.fit) {
          this.$nextTick(() => this.drawActivityFitChart(activityId));
        }
      } catch (_err) {
        this.fitErrors = { ...this.fitErrors, [key]: 'Network error while downloading FIT breakdown' };
      } finally {
        this.fitFetchingId = null;
      }
    },

    activityFitData(a) {
      if (!a) return null;
      const cached = this.activityDetailsCache[String(a.activity_id)];
      return cached && cached.fit ? cached.fit : null;
    },

    activityFitInsightLine(a) {
      const fit = this.activityFitData(a);
      if (!fit) return '';
      if (this.isStrength(a) && Array.isArray(fit.sets) && fit.sets.length > 0) {
        const parts = [`${fit.sets.length} sets`];
        const works = fit.sets.map((s) => Number(s.duration_s)).filter((v) => Number.isFinite(v) && v > 0);
        const rests = fit.sets.map((s) => Number(s.rest_after_s)).filter((v) => Number.isFinite(v) && v > 0);
        if (works.length > 0) {
          parts.push(`avg work ${Math.round(works.reduce((acc, v) => acc + v, 0) / works.length)}s`);
        }
        if (rests.length > 0) {
          parts.push(`avg rest ${Math.round(rests.reduce((acc, v) => acc + v, 0) / rests.length)}s`);
        }
        return parts.join(' · ');
      }
      const ins = fit.insights;
      if (!ins) return '';
      const parts = [];
      if (ins.pace_split === 'negative') parts.push('Negative split');
      else if (ins.pace_split === 'positive') parts.push('Positive split');
      else if (ins.pace_split === 'even') parts.push('Even split');
      if (ins.hr_drift_bpm !== null && ins.hr_drift_bpm !== undefined && ins.first_half_hr && ins.second_half_hr) {
        const sign = ins.hr_drift_bpm > 0 ? '+' : '';
        parts.push(`HR drift ${sign}${ins.hr_drift_bpm} bpm (${ins.first_half_hr} → ${ins.second_half_hr})`);
      }
      return parts.join(' · ');
    },

    activityFitLaps(a) {
      const fit = this.activityFitData(a);
      const laps = fit && Array.isArray(fit.laps) ? fit.laps : [];
      return laps.map((lp) => {
        let speedText = '—';
        if (lp.avg_speed_kmh > 0) {
          if (this.isRunning(a)) {
            const secPerKm = Math.round(3600 / lp.avg_speed_kmh);
            speedText = `${Math.floor(secPerKm / 60)}:${String(secPerKm % 60).padStart(2, '0')} /km`;
          } else {
            speedText = `${Number(lp.avg_speed_kmh).toFixed(1)} km/h`;
          }
        }
        return {
          key: `${a.activity_id}-lap-${lp.idx}`,
          label: `Lap ${lp.idx}`,
          dist: lp.distance_m > 0 ? this.fmtDistance(lp.distance_m) : this.fmtDuration(lp.duration_s),
          speed: speedText,
          hr: lp.avg_hr ? `${lp.avg_hr} bpm` : '—',
          extra: lp.avg_power_w ? `${lp.avg_power_w} W` : (lp.ascent_m ? `+${Math.round(lp.ascent_m)} m` : ''),
        };
      });
    },

    drawActivityFitChart(activityId) {
      if (_charts.activityFit) {
        _charts.activityFit.destroy();
        _charts.activityFit = null;
      }
      if (!window.Chart) return;
      const key = String(activityId);
      const act = this.activities.find((item) => String(item.activity_id) === key);
      const cached = this.activityDetailsCache[key];
      const fit = cached && cached.fit;
      if (!act || !fit || !fit.series || !Array.isArray(fit.series.t_min) || fit.series.t_min.length < 2) return;
      const canvas = document.getElementById(`fit-chart-${key}`);
      if (!canvas) return;
      const ctx = canvas.getContext('2d');
      if (!ctx) return;

      const styles = getComputedStyle(document.body);
      const cssVar = (name, fb) => (styles.getPropertyValue(name) || '').trim() || fb;
      const textMuted = cssVar('--text-muted', '#94a3b8');
      const borderCol = cssVar('--border', 'rgba(148,163,184,0.18)');
      const labels = fit.series.t_min.map((t) => `${Number(t).toFixed(t >= 10 ? 0 : 1)}m`);
      const datasets = [];
      const scales = {
        x: {
          grid: { display: false },
          ticks: { color: textMuted, maxTicksLimit: 7, font: { size: 11 } },
        },
      };

      if (Array.isArray(fit.series.hr)) {
        const validHr = fit.series.hr.map(Number).filter((v) => Number.isFinite(v) && v >= 30 && v <= 240);
        const hrMin = validHr.length ? Math.max(40, Math.floor((Math.min(...validHr) - 10) / 10) * 10) : null;
        const hrMax = validHr.length ? Math.ceil((Math.max(...validHr) + 10) / 10) * 10 : null;
        datasets.push({
          label: 'HR (bpm)',
          data: fit.series.hr,
          borderColor: '#fb7185',
          backgroundColor: 'rgba(251, 113, 133, 0.10)',
          borderWidth: 2,
          pointRadius: 0,
          tension: 0.25,
          yAxisID: 'yHr',
          fill: this.isStrength(act),
        });
        scales.yHr = {
          position: 'left',
          ...(hrMin !== null && hrMax !== null && hrMax > hrMin ? { min: hrMin, max: hrMax } : {}),
          grid: { color: borderCol },
          ticks: { color: '#fb7185', maxTicksLimit: 4, font: { size: 11 } },
        };
      }

      if (this.isRunning(act) && Array.isArray(fit.series.pace_sec)) {
        const rawPaces = fit.series.pace_sec.map(Number).filter((v) => Number.isFinite(v) && v > 0);
        const reasonable = rawPaces.filter((v) => v <= 1200);
        const pacePool = (reasonable.length >= 5 ? reasonable : rawPaces).slice().sort((a, b) => a - b);
        let paceMin = null;
        let paceMax = null;
        if (pacePool.length >= 2) {
          const p05 = pacePool[Math.floor((pacePool.length - 1) * 0.05)];
          const p95 = pacePool[Math.floor((pacePool.length - 1) * 0.95)];
          paceMin = Math.max(120, Math.floor((p05 - 20) / 15) * 15);
          paceMax = Math.ceil((p95 + 20) / 15) * 15;
          if (paceMax <= paceMin) paceMax = paceMin + 60;
        }
        datasets.push({
          label: 'Pace (/km)',
          data: fit.series.pace_sec,
          borderColor: '#38bdf8',
          borderWidth: 1.8,
          pointRadius: 0,
          tension: 0.25,
          yAxisID: 'ySec',
        });
        scales.ySec = {
          position: 'right',
          reverse: true,
          ...(paceMin !== null && paceMax !== null ? { min: paceMin, max: paceMax } : {}),
          grid: { display: false },
          ticks: {
            color: '#38bdf8',
            maxTicksLimit: 4,
            font: { size: 11 },
            callback: (v) => {
              const s = Math.round(Number(v));
              return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
            },
          },
        };
      } else if (this.isCycling(act) && Array.isArray(fit.series.speed_kmh)) {
        datasets.push({
          label: 'Speed (km/h)',
          data: fit.series.speed_kmh,
          borderColor: '#38bdf8',
          borderWidth: 1.8,
          pointRadius: 0,
          tension: 0.25,
          yAxisID: 'ySec',
        });
        scales.ySec = {
          position: 'right',
          grid: { display: false },
          ticks: { color: '#38bdf8', maxTicksLimit: 4, font: { size: 11 } },
        };
      } else if (!this.isStrength(act) && Array.isArray(fit.series.alt_m)) {
        datasets.push({
          label: 'Elevation (m)',
          data: fit.series.alt_m,
          borderColor: '#94a3b8',
          backgroundColor: 'rgba(148, 163, 184, 0.12)',
          borderWidth: 1.5,
          borderDash: [4, 3],
          pointRadius: 0,
          tension: 0.2,
          fill: true,
          yAxisID: 'ySec',
        });
        scales.ySec = {
          position: 'right',
          grid: { display: false },
          ticks: { color: textMuted, maxTicksLimit: 4, font: { size: 11 } },
        };
      }

      const activeIntervals = this.isStrength(act) && Array.isArray(fit.active_intervals) ? fit.active_intervals : [];
      const setBandPlugin = {
        id: 'fitSetBands',
        beforeDatasetsDraw(chart) {
          if (activeIntervals.length === 0) return;
          const xScale = chart.scales.x;
          const area = chart.chartArea;
          const tArr = fit.series.t_min;
          if (!xScale || !area || !tArr.length) return;
          const minT = Number(tArr[0]);
          const maxT = Number(tArr[tArr.length - 1]);
          const span = Math.max(0.01, maxT - minT);
          chart.ctx.save();
          chart.ctx.fillStyle = 'rgba(56, 189, 248, 0.16)';
          for (const pair of activeIntervals) {
            const x1 = area.left + (Math.max(0, Math.min(span, pair[0] - minT)) / span) * (area.right - area.left);
            const x2 = area.left + (Math.max(0, Math.min(span, pair[1] - minT)) / span) * (area.right - area.left);
            chart.ctx.fillRect(x1, area.top, Math.max(2, x2 - x1), area.bottom - area.top);
          }
          chart.ctx.restore();
        },
      };

      _charts.activityFit = new window.Chart(ctx, {
        type: 'line',
        data: { labels, datasets },
        plugins: [setBandPlugin],
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: false,
          interaction: { mode: 'index', intersect: false },
          plugins: {
            legend: {
              display: datasets.length > 1,
              position: 'top',
              align: 'end',
              labels: { color: textMuted, boxWidth: 10, boxHeight: 3, font: { size: 11 } },
            },
            tooltip: {
              callbacks: {
                label: (item) => {
                  if (item.dataset.label === 'Pace (/km)') {
                    const s = Math.round(Number(item.raw));
                    return `Pace: ${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')} /km`;
                  }
                  return `${item.dataset.label}: ${item.raw}`;
                },
              },
            },
          },
          scales,
        },
      });
    },

    async loadActivityDetails(activityId) {
      const key = String(activityId);
      if (this.activityDetailsCache[key] || this.activityDetailsLoading[key]) return;
      this.activityDetailsLoading = { ...this.activityDetailsLoading, [key]: true };
      try {
        const resp = await fetch(`/api/activities/${encodeURIComponent(key)}/details`, { cache: 'no-store' });
        if (!resp.ok) return;
        const data = await resp.json();
        this.activityDetailsCache = { ...this.activityDetailsCache, [key]: data };
      } catch (_err) {
        // Non-fatal lazy details fetch error
      } finally {
        const nextLoading = { ...this.activityDetailsLoading };
        delete nextLoading[key];
        this.activityDetailsLoading = nextLoading;
      }
    },

    _fmtDeltaTag(deltas, key, unit, lowerIsBetter = false) {
      const d = deltas && deltas[key];
      if (!d || d.delta === null || d.delta === undefined || !Number.isFinite(Number(d.delta))) return '';
      const val = Number(d.delta);
      if (Math.abs(val) < 0.1) return `same vs ${d.sessions}d`;
      const sign = val > 0 ? '+' : '−';
      const rounded = Math.abs(val) >= 10 ? Math.round(Math.abs(val)) : Math.abs(val).toFixed(1);
      const hint = lowerIsBetter ? (val < 0 ? ' (better)' : '') : (val > 0 ? '' : '');
      return `${sign}${rounded} ${unit} vs avg${hint}`;
    },

    activityMoreMetricsLabel(a) {
      if (!a) return 'More telemetry';
      const ds = (this.activityDetailsCache[String(a.activity_id)] && this.activityDetailsCache[String(a.activity_id)].detail) || a.detail_summary;
      if (this.isRunning(a) || (ds && (ds.gct_ms !== undefined || ds.vertical_ratio_pct !== undefined))) {
        return 'Running dynamics & telemetry';
      }
      return 'More telemetry';
    },

    activityMoreMetrics(a) {
      if (!a) return [];
      const key = String(a.activity_id);
      const cached = this.activityDetailsCache[key];
      const ds = (cached && cached.detail) || a.detail_summary || {};
      const deltas = (cached && cached.deltas) || {};
      const items = [];
      const push = (mKey, label, value, sub = '', title = '') => {
        if (value !== null && value !== undefined && value !== '' && value !== '—') {
          items.push({ key: mKey, label, value, sub, title });
        }
      };
      push('cadence_stride', 'Cadence / Stride', this.fmtCadenceStride(a));
      if (ds.gct_ms !== undefined && ds.gct_ms !== null) {
        const d = this._fmtDeltaTag(deltas, 'gct_ms', 'ms', true);
        push('gct', 'Ground contact', `${ds.gct_ms} ms`, ['good <272 ms', d].filter(Boolean).join(' · '));
      }
      if (ds.vertical_ratio_pct !== undefined && ds.vertical_ratio_pct !== null) {
        const d = this._fmtDeltaTag(deltas, 'vertical_ratio_pct', '%', true);
        push('vratio', 'Vertical ratio', `${ds.vertical_ratio_pct}%`, ['efficient <8.5%', d].filter(Boolean).join(' · '));
      }
      if (ds.vertical_osc_cm !== undefined && ds.vertical_osc_cm !== null) {
        const d = this._fmtDeltaTag(deltas, 'vertical_osc_cm', 'cm', true);
        push('vosc', 'Vertical bounce', `${ds.vertical_osc_cm} cm`, ['typical 6–10 cm', d].filter(Boolean).join(' · '));
      }
      if (ds.avg_power_w !== undefined && ds.avg_power_w !== null) {
        const npTitle = ds.norm_power_w ? `Normalized power: ${ds.norm_power_w} W` : '';
        const d = this._fmtDeltaTag(deltas, 'avg_power_w', 'W', false);
        push('power', 'Running power', `${ds.avg_power_w} W`, d, npTitle);
      }
      if (Number(a.duration_s || 0) >= 1200 && Number(a.water_ml || 0) > 0) {
        push('water', 'Est. sweat', `${a.water_ml} ml`);
      }
      if (ds.avg_temp_c !== undefined && ds.avg_temp_c !== null) {
        push('temp', 'Avg temp', `${ds.avg_temp_c}°C`);
      }
      if (ds.min_hr !== undefined && ds.min_hr !== null) {
        push('min_hr', 'Min HR', `${ds.min_hr} bpm`);
      }
      return items;
    },

    activitySplits(a) {
      if (!a) return [];
      const cached = this.activityDetailsCache[String(a.activity_id)];
      const rawSplits = cached && cached.detail && Array.isArray(cached.detail.splits) ? cached.detail.splits : [];
      if (rawSplits.length === 0) return [];
      const isInterval = (sp) => String(sp.split_type || '').toUpperCase().startsWith('INTERVAL_');
      const isRwd = (sp) => String(sp.split_type || '').toUpperCase().startsWith('RWD_');
      let selected = rawSplits.some(isInterval)
        ? rawSplits.filter(isInterval)
        : (rawSplits.some(isRwd) ? rawSplits.filter(isRwd) : rawSplits);
      selected = selected.filter((sp) => {
        const hasDist = sp.distance_m !== undefined && sp.distance_m !== null;
        const dist = Number(sp.distance_m || 0);
        const dur = Number(sp.duration_s || 0);
        if (hasDist && dist < 100) return false;
        if (!hasDist && dur < 15) return false;
        return true;
      });
      if (selected.length < 2) return [];
      return selected.map((sp, idx) => {
        const rawType = String(sp.split_type || `Split ${idx + 1}`);
        const type = rawType.replace(/^(RWD_|INTERVAL_)/, '').replace(/_/g, ' ').toLowerCase().replace(/^\w/, (c) => c.toUpperCase());
        const dist = sp.distance_m > 0 ? this.fmtDistance(sp.distance_m) : '—';
        let speedText = '—';
        if (sp.avg_speed_kmh > 0) {
          if (this.isRunning(a)) {
            const secPerKm = Math.round(3600 / sp.avg_speed_kmh);
            speedText = `${Math.floor(secPerKm / 60)}:${String(secPerKm % 60).padStart(2, '0')} /km`;
          } else {
            speedText = `${Number(sp.avg_speed_kmh).toFixed(1)} km/h`;
          }
        }
        return {
          key: `${a.activity_id}-sp-${idx}`,
          type: sp.count > 1 ? `${type} (×${sp.count})` : type,
          dist,
          speed: speedText,
          hr: sp.avg_hr ? `${sp.avg_hr} bpm` : '—',
          power: sp.avg_power_w ? `${sp.avg_power_w} W` : '',
        };
      });
    },

    isRunning(a) {
      return typeof a.activity_type === 'string' && a.activity_type.toLowerCase().includes('run');
    },

    isStrength(a) {
      return String((a && a.activity_type) || '').toLowerCase() === 'strength_training';
    },

    isCycling(a) {
      const k = String((a && a.activity_type) || '').toLowerCase();
      return k === 'cycling' || k === 'road_biking' || k === 'indoor_cycling'
        || k === 'mountain_biking' || k === 'virtual_ride' || k.includes('cycl') || k.includes('bik');
    },

    hasPauseTime(a) {
      return a.moving_duration_s !== null && a.moving_duration_s !== undefined
        && Number(a.moving_duration_s) > 0
        && a.moving_ratio !== null && a.moving_ratio !== undefined && a.moving_ratio < 0.9;
    },

    activityLoadBadge(a) {
      if (!a) return null;
      const nativeLoad = Number(a.training_load);
      let val = null;
      let isEstimated = false;
      if (Number.isFinite(nativeLoad) && nativeLoad > 0) {
        val = Math.round(nativeLoad);
      } else if (a.effective_load !== null && a.effective_load !== undefined && Number(a.effective_load) > 0) {
        val = Math.round(Number(a.effective_load) * 1.35);
        isEstimated = a.load_source === 'trimp_fallback';
      }
      if (val === null || val <= 0) return null;
      let label = 'Light';
      let style = 'background:rgba(56,189,248,0.16);color:var(--primary);';
      if (val >= 120) {
        label = 'Very hard';
        style = 'background:rgba(244,91,105,0.16);color:var(--error);';
      } else if (val >= 60) {
        label = 'Hard';
        style = 'background:rgba(245,185,66,0.16);color:var(--warning);';
      } else if (val >= 25) {
        label = 'Moderate';
        style = 'background:rgba(45,212,143,0.16);color:var(--success);';
      }
      return {
        label,
        val,
        text: `${label} · ${isEstimated ? '~' : ''}${val}`,
        title: isEstimated
          ? `Estimated load from HR zones (TRIMP calibrated): ~${val}`
          : `Garmin Training Load: ${val}`,
        style,
      };
    },

    formatPrBadgeText(prLabels) {
      if (!Array.isArray(prLabels) || prLabels.length === 0) return '';
      if (prLabels.length > 1) return `PR · ${prLabels.length} bests`;
      const raw = String(prLabels[0] || '').toLowerCase();
      if (raw.includes('climb rate')) return 'PR · Climb rate';
      if (raw.includes('climb')) return 'PR · Climb';
      if (raw.includes('longest')) return 'PR · Distance';
      if (raw.includes('pace')) return 'PR · Pace';
      if (raw.includes('avg') || raw.includes('speed')) return 'PR · Speed';
      return 'PR';
    },

    activityHeaderChips(a) {
      const chips = [];
      const typeRaw = String(a.activity_type || 'other').toLowerCase();
      const typeLabel = this.formatActivityType(typeRaw);
      const nameLower = String(a.name || '').trim().toLowerCase();
      const typeLower = typeLabel.toLowerCase();
      const synonymGroups = [
        ['biking', 'cycling', 'bike', 'ride'],
        ['running', 'run', 'jog'],
        ['walking', 'walk', 'stroll'],
        ['strength', 'weights', 'lifting', 'gym'],
        ['floor climbing', 'stairs', 'climb', 'stair'],
      ];
      const hasSynonymOverlap = synonymGroups.some(
        (grp) => grp.some((tok) => typeLower.includes(tok)) && grp.some((tok) => nameLower.includes(tok))
      );
      const typeRedundant = Boolean(
        nameLower
        && (nameLower === typeLower || nameLower.includes(typeLower) || typeLower.includes(nameLower) || hasSynonymOverlap)
      );
      if (!typeRedundant && typeLabel) {
        chips.push({ key: 'type', text: typeLabel, cls: 'type-chip', style: '' });
      }

      const isWalkLike = typeRaw.includes('walk') || typeRaw.includes('hik');
      const teLower = String(a.training_effect_label || '').trim().toLowerCase();
      const effortTag = String(a.effort_tag || '').trim();
      const effortTagIsTe = Boolean(effortTag && teLower && effortTag.toLowerCase() === teLower);

      if (isWalkLike && effortTag && !effortTagIsTe) {
        chips.push({ key: 'effort', text: effortTag, cls: 'route-chip', style: '' });
      } else {
        const loadBadge = this.activityLoadBadge(a);
        if (loadBadge) {
          chips.push({
            key: 'load',
            text: loadBadge.text,
            title: loadBadge.title,
            cls: 'effort-chip tabular-nums',
            style: loadBadge.style,
          });
        } else if (effortTag && !effortTagIsTe) {
          chips.push({ key: 'effort', text: effortTag, cls: 'effort-chip', style: '' });
        }
      }

      if (a.route_shape) {
        chips.push({ key: 'route', text: a.route_shape, cls: 'route-chip', style: '' });
      }
      const prLabels = (
        this.activityPrs
        && this.activityPrs.pr_badges_by_activity
        && this.activityPrs.pr_badges_by_activity[String(a.activity_id)]
      ) || [];
      if (prLabels.length > 0) {
        chips.push({
          key: 'pr',
          text: this.formatPrBadgeText(prLabels),
          title: prLabels.join(' · '),
          cls: 'pr-badge',
          style: '',
        });
      }
      return chips;
    },

    fmtCombinedCalories(a) {
      if (!a || a.calories === null || a.calories === undefined) return '';
      const total = `${this.fmtInt(a.calories)} kcal`;
      if (a.net_active_kcal !== null && a.net_active_kcal !== undefined) {
        return `${total} · ${Math.round(Number(a.net_active_kcal)).toLocaleString()} active`;
      }
      return total;
    },

    activitySummaryMetrics(a) {
      const items = [];
      const pushIf = (key, label, value, sub = '') => {
        if (value !== null && value !== undefined && value !== '' && value !== '—') {
          items.push({ key, label, value, sub });
        }
      };
      const kind = String(a.activity_type || '').toLowerCase();
      const loadVal = a.training_load !== null && a.training_load !== undefined && Number(a.training_load) > 0
        ? String(Math.round(Number(a.training_load)))
        : '';

      if (this.isRunning(a)) {
        pushIf('time', this.hasPauseTime(a) ? 'Moving / Total' : 'Time', this.fmtMovingTotal(a));
        pushIf('distance', 'Distance', Number(a.distance_m) > 0 ? this.fmtDistance(a.distance_m) : '');
        pushIf('speed', 'Pace', this.fmtSpeedOrPace(a));
        pushIf('hr_pair', 'HR avg / max', this.fmtHrPair(a.avg_hr, a.max_hr), 'bpm');
      } else if (this.isCycling(a)) {
        pushIf('time', this.hasPauseTime(a) ? 'Moving / Total' : 'Time', this.fmtMovingTotal(a));
        pushIf('distance', 'Distance', Number(a.distance_m) > 0 ? this.fmtDistance(a.distance_m) : '');
        pushIf('speed', 'Speed', this.fmtSpeedOrPace(a));
        pushIf('hr_pair', 'HR avg / max', this.fmtHrPair(a.avg_hr, a.max_hr), 'bpm');
      } else if (kind === 'floor_climbing') {
        pushIf('time', 'Time', this.fmtDuration(a.duration_s));
        pushIf('elevation', 'Elevation', this.fmtElevation(a.elevation_gain_m, a.elevation_loss_m));
        pushIf('vam', 'Climb rate', this.fmtVam(a));
        pushIf('hr_pair', 'HR avg / max', this.fmtHrPair(a.avg_hr, a.max_hr), 'bpm');
      } else if (this.isStrength(a)) {
        pushIf('time', 'Time', this.fmtDuration(a.duration_s));
        const sr = this.fmtWatchStrengthSetsReps(a);
        if (sr) {
          pushIf('sets_reps', 'Sets / Reps', sr, 'est.');
        } else {
          pushIf('calories', 'Calories', this.fmtCombinedCalories(a));
        }
        pushIf('load', 'Load', loadVal);
        pushIf('hr_pair', 'HR avg / max', this.fmtHrPair(a.avg_hr, a.max_hr), 'bpm');
      } else {
        pushIf('time', this.hasPauseTime(a) ? 'Moving / Total' : 'Time', this.fmtMovingTotal(a));
        if (Number(a.distance_m) > 0) {
          pushIf('distance', 'Distance', this.fmtDistance(a.distance_m));
        } else if (a.steps) {
          pushIf('steps', 'Steps', this.fmtInt(a.steps));
        }
        const spd = this.fmtSpeedOrPace(a);
        if (spd && spd !== '—') {
          pushIf('speed', 'Speed', spd);
        } else if (a.elevation_gain_m !== null && a.elevation_gain_m !== undefined && Number(a.elevation_gain_m) > 0) {
          pushIf('elevation', 'Elevation', this.fmtElevation(a.elevation_gain_m, a.elevation_loss_m));
        }
        pushIf('hr_pair', 'HR avg / max', this.fmtHrPair(a.avg_hr, a.max_hr), 'bpm');
      }
      return items.slice(0, 4);
    },

    activityDetailMetrics(a) {
      const summaryKeys = new Set(this.activitySummaryMetrics(a).map((m) => m.key));
      const items = [];
      const pushIf = (key, label, value) => {
        if (value !== null && value !== undefined && value !== '' && value !== '—') {
          items.push({ key, label, value });
        }
      };

      if (!summaryKeys.has('calories')) {
        pushIf('calories', 'Calories', this.fmtCombinedCalories(a));
      }

      if (!summaryKeys.has('body_battery')) {
        pushIf('body_battery', 'Body Battery', this.fmtEnergyDrain(a.diff_body_battery));
      }

      if (!summaryKeys.has('hr_pair')) {
        pushIf('hr_pair', 'HR avg / max', this.fmtHrPair(a.avg_hr, a.max_hr));
      }

      if (!summaryKeys.has('elevation')) {
        const hasElev = (a.elevation_gain_m !== null && a.elevation_gain_m !== undefined && Number(a.elevation_gain_m) > 0)
          || (a.elevation_loss_m !== null && a.elevation_loss_m !== undefined && Number(a.elevation_loss_m) > 0);
        if (hasElev) {
          pushIf('elevation', 'Elevation (+ / −)', this.fmtElevation(a.elevation_gain_m, a.elevation_loss_m));
        }
      }

      if (!summaryKeys.has('steps') && !this.isRunning(a) && !this.isCycling(a) && !this.isStrength(a) && a.steps) {
        pushIf('steps', 'Steps', this.fmtInt(a.steps));
      }

      pushIf('gap', 'Flat-equiv. dist.', this.fmtGapDistance(a));

      if (!summaryKeys.has('vam')) {
        pushIf('vam', 'Climb rate', this.fmtVam(a));
      }

      const ds = (this.activityDetailsCache[String(a.activity_id)] && this.activityDetailsCache[String(a.activity_id)].detail) || a.detail_summary;
      if (ds && ds.stamina_start_pct !== undefined && ds.stamina_end_pct !== undefined) {
        pushIf('stamina', 'Stamina', `${ds.stamina_start_pct}% → ${ds.stamina_end_pct}%`);
      }
      if (ds && (ds.workout_feel_label || ds.workout_rpe)) {
        const parts = [];
        if (ds.workout_feel_label) parts.push(ds.workout_feel_label);
        if (ds.workout_rpe) parts.push(`RPE ${ds.workout_rpe}/10`);
        pushIf('rpe_feel', 'Feel / RPE', parts.join(' · '));
      }

      const teParts = [];
      const hasLoadShown = summaryKeys.has('load') || Boolean(this.activityLoadBadge(a));
      if (!hasLoadShown && a.training_load !== null && a.training_load !== undefined && Number(a.training_load) > 0) {
        teParts.push(`Load ${Math.round(Number(a.training_load))}`);
      }
      const hasAero = a.aerobic_te !== null && a.aerobic_te !== undefined;
      const hasAnaero = a.anaerobic_te !== null && a.anaerobic_te !== undefined;
      if (hasAero || hasAnaero) {
        const teNums = `Aero ${Number(a.aerobic_te || 0).toFixed(1)} / Anaero ${Number(a.anaerobic_te || 0).toFixed(1)}`;
        teParts.push(a.training_effect_label ? `${teNums} (${a.training_effect_label})` : teNums);
      } else if (a.training_effect_label) {
        teParts.push(a.training_effect_label);
      }
      if (teParts.length > 0) {
        pushIf('training_effect', 'Training Effect', teParts.join(' · '));
      }

      return items;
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

    fmtCadenceStride(a) {
      const isWalk = a && a.activity_type === 'walking';
      const parts = [];
      if (a.cadence_spm && !(isWalk && a.cadence_spm < 50)) {
        parts.push(`${a.cadence_spm} spm`);
      }
      if (a.stride_length_cm && !(isWalk && a.stride_length_cm > 130)) {
        parts.push(`${a.stride_length_cm} cm`);
      }
      return parts.length ? parts.join(' · ') : '—';
    },

    fmtGapDistance(a) {
      if (!a || a.gap_distance_m === null || a.gap_distance_m === undefined) return '';
      const raw = Number(a.distance_m || 0);
      const gap = Number(a.gap_distance_m);
      if (gap - raw < 50) return '';
      return `${(gap / 1000).toFixed(2)} km`;
    },

    fmtVam(a) {
      if (!a || a.vam_m_per_h === null || a.vam_m_per_h === undefined) return '';
      return `${Math.round(Number(a.vam_m_per_h))} m/h`;
    },

    fmtWatchStrengthSetsReps(a) {
      const ws = a && a.watch_strength_summary;
      if (!ws) return '';
      const parts = [];
      if (ws.total_sets !== null && ws.total_sets !== undefined) parts.push(`${ws.total_sets} sets`);
      if (ws.total_reps !== null && ws.total_reps !== undefined) parts.push(`${ws.total_reps} reps`);
      return parts.join(' · ');
    },

    fmtWatchStrengthExercises(a) {
      const ws = a && a.watch_strength_summary;
      if (!ws || !Array.isArray(ws.categories) || ws.categories.length === 0) return '';
      const pretty = ws.categories.slice(0, 6).map((c) => this.formatActivityType(c.toLowerCase()));
      if (ws.categories.length > 6) pretty.push(`+${ws.categories.length - 6} more`);
      return pretty.join(' · ');
    },

    fmtWatchStrength(a) {
      const ws = a && a.watch_strength_summary;
      if (!ws) return '';
      const parts = [];
      if (ws.total_sets !== null && ws.total_sets !== undefined) parts.push(`${ws.total_sets} sets`);
      if (ws.total_reps !== null && ws.total_reps !== undefined) parts.push(`${ws.total_reps} reps`);
      if (Array.isArray(ws.categories) && ws.categories.length > 0) {
        const pretty = ws.categories.slice(0, 5).map((c) => this.formatActivityType(c.toLowerCase()));
        if (ws.categories.length > 5) pretty.push(`+${ws.categories.length - 5} more`);
        parts.push(pretty.join(', '));
      }
      return parts.join(' · ');
    },

    setLoadChartMode(mode) {
      this.loadChartMode = mode === 'acwr' ? 'acwr' : 'form';
      this.updateSpotlightState();
      this.$nextTick(() => this.drawSpotlight(false));
    },

    formatFormStatus(status) {
      const map = {
        light: 'Light load',
        fresh: 'Fresh',
        optimal: 'Optimal',
        productive: 'Productive',
        fatigued: 'Fatigued',
        overreaching: 'Overreaching',
        warming_up: 'Building',
        insufficient_data: 'Building',
      };
      return map[status] || 'Building';
    },

    formatRampHint(pmc) {
      if (!pmc || pmc.ramp_warning === null || pmc.ramp_warning === undefined) return '';
      if (pmc.ramp_warning === 'high') return 'High jump';
      if (pmc.ramp_warning === 'elevated') return 'Fast build';
      if (pmc.ramp_warning === 'declining') return 'Declining';
      return 'Steady';
    },

    formStatusTone(status) {
      if (status === 'light') return 'var(--primary)';
      if (status === 'fresh' || status === 'optimal' || status === 'productive') return 'var(--success)';
      if (status === 'fatigued') return 'var(--warning)';
      if (status === 'overreaching') return 'var(--error)';
      return 'var(--text-muted)';
    },

    formStatusNote(pmc) {
      if (!pmc || pmc.tsb === null || pmc.tsb === undefined) {
        return 'Needs at least 28 days of workout history to build your long-term fitness curve.';
      }
      const notes = {
        light: 'Light recent load — rested and ready to build back up.',
        fresh: 'Fresh: well rested and ready for a harder session or big day.',
        optimal: 'Optimal: good balance of fitness and recovery for steady training.',
        productive: 'Productive: healthy training load helping build fitness over time.',
        fatigued: 'Fatigued: short-term tiredness is elevated — prioritize easy days or rest.',
        overreaching: 'Overreaching: heavy fatigue accumulated — schedule recovery days.',
      };
      return notes[pmc.form_status] || 'Shaded amber when Fatigue is above Fitness; blue when rested.';
    },

    loadDivergenceNote(pmc, acwr) {
      const aStatus = acwr && acwr.status;
      const fStatus = pmc && pmc.form_status;
      const acwrHigh = aStatus === 'elevated' || aStatus === 'high';
      const formFresh = fStatus === 'fresh' || fStatus === 'light';
      const acwrLow = aStatus === 'low';
      const formTired = fStatus === 'fatigued' || fStatus === 'overreaching';
      if ((acwrHigh && formFresh) || (acwrLow && formTired)) {
        return 'Why these can differ: Load Ratio compares your last 7d to your 28d average, while Fitness/Fatigue uses a 42d curve — a recent ramp after a lighter month can raise Load Ratio while 42d form still reads fresh.';
      }
      return '';
    },

    loadRatioMeter() {
      const pmc = (this.today && this.today.pmc) || (this.insights && this.insights.pmc) || {};
      const lr = pmc.load_ratio;
      if (lr === null || lr === undefined || !Number.isFinite(Number(lr))) return null;
      const ratio = Number(lr);
      // Scale 0.0x .. 2.0x -> 0..100%; optimal 0.8x..1.3x -> 40%..65%
      const pct = Math.max(0, Math.min(100, (ratio / 2.0) * 100));
      let hint = 'Optimal (0.8–1.3×)';
      let color = 'var(--success)';
      if (ratio < 0.8) {
        hint = 'Light (<0.8×)';
        color = 'var(--primary)';
      } else if (ratio > 1.5) {
        hint = 'High (>1.5×)';
        color = 'var(--error)';
      } else if (ratio > 1.3) {
        hint = 'Elevated (1.3–1.5×)';
        color = 'var(--warning)';
      }
      return {
        text: `${ratio.toFixed(2)}×`,
        pct: Math.round(pct),
        hint,
        color,
      };
    },

    vo2Scale() {
      const vo2 = this.today && this.today.vo2_max;
      const n = vo2 && vo2.norms;
      if (!vo2 || vo2.value === null || vo2.value === undefined || !n || !n.thresholds) return null;
      const th = n.thresholds;
      const minV = th.fair - 6;
      const maxV = th.superior + 6;
      const span = maxV - minV;
      if (span <= 0) return null;
      const toPct = (val) => Math.max(2, Math.min(98, ((val - minV) / span) * 100));
      const segments = [
        { label: 'Poor', width: ((th.fair - minV) / span) * 100, color: '#ef4444' },
        { label: 'Fair', width: ((th.good - th.fair) / span) * 100, color: '#f59e0b' },
        { label: 'Good', width: ((th.excellent - th.good) / span) * 100, color: '#22c55e' },
        { label: 'Excellent', width: ((th.superior - th.excellent) / span) * 100, color: '#38bdf8' },
        { label: 'Superior', width: ((maxV - th.superior) / span) * 100, color: '#a78bfa' },
      ];
      const colorMap = {
        Poor: '#ef4444',
        Fair: '#f59e0b',
        Good: '#22c55e',
        Excellent: '#38bdf8',
        Superior: '#a78bfa',
      };
      const sexLabel = n.gender === 'male' ? 'Men' : 'Women';
      const rightLabel = n.next_category && n.to_next !== null && n.to_next !== undefined
        ? `${n.category} · +${Number(n.to_next).toFixed(1)} to ${n.next_category}`
        : `${n.category} · top tier`;
      return {
        leftLabel: `Norms · ${sexLabel} ${n.age_bracket}`,
        rightLabel,
        markerPct: toPct(Number(vo2.value)),
        markerColor: colorMap[n.category] || 'var(--c-vo2)',
        segments,
        ticks: [th.fair, th.good, th.excellent, th.superior].map((v) => String(v)),
      };
    },

    weightBmiScale() {
      const w = this.today && this.today.weight;
      if (!w || w.bmi === null || w.bmi === undefined) return null;
      const bmiVal = Number(w.bmi);
      const minB = 16;
      const maxB = 35;
      const span = maxB - minB;
      const toPct = (val) => Math.max(2, Math.min(98, ((val - minB) / span) * 100));
      let status = 'Healthy';
      let color = 'var(--success)';
      if (bmiVal < 18.5) {
        status = 'Underweight';
        color = 'var(--warning)';
      } else if (bmiVal >= 30) {
        status = 'Obese';
        color = 'var(--error)';
      } else if (bmiVal >= 25) {
        status = 'Overweight';
        color = 'var(--warning)';
      }
      const hasGoal = w.goal_bmi !== null && w.goal_bmi !== undefined;
      return {
        bmi: bmiVal.toFixed(1),
        status,
        color,
        currentPct: toPct(bmiVal),
        goalBmi: hasGoal ? Number(w.goal_bmi).toFixed(1) : null,
        goalPct: hasGoal ? toPct(Number(w.goal_bmi)) : null,
        healthyLeftPct: ((18.5 - minB) / span) * 100,
        healthyWidthPct: ((25.0 - 18.5) / span) * 100,
      };
    },

    fmtWeightEta(w) {
      if (!w || !w.goal_kg) return '—';
      if (w.eta_status === 'reached') return 'Reached';
      if (w.eta_status === 'stalled') return 'Near maintenance';
      if (w.eta_status === 'moving_away') return 'Moving away';
      if (w.eta_status === 'insufficient_data') return 'Need more weigh-ins';
      if (w.eta_status === 'on_track' && w.eta_days !== null && w.eta_days !== undefined) {
        if (w.eta_days > 365) return 'Near maintenance';
        if (w.eta_days <= 90) return `~${w.eta_days}d`;
        if (w.eta_date) {
          const dt = new Date(`${w.eta_date}T00:00:00`);
          if (!Number.isNaN(dt.getTime())) {
            const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
            return `~${months[dt.getMonth()]} ${dt.getFullYear()}`;
          }
        }
        return `~${Math.round(w.eta_days / 7)} wk`;
      }
      return '—';
    },

    todayLoadTarget() {
      const lt = this.today && this.today.load_target;
      if (!lt || lt.max_load === null || lt.max_load === undefined) return null;
      const scaleMax = Math.max(Number(lt.scale_max) || 1, Number(lt.max_load) || 1, Number(lt.actual_load) || 0, 1);
      const minLoad = Math.max(0, Number(lt.min_load) || 0);
      const maxLoad = Math.max(minLoad, Number(lt.max_load) || 0);
      const actual = Math.max(0, Number(lt.actual_load) || 0);
      const statusColor = lt.status === 'on_target'
        ? 'var(--success)'
        : (lt.status === 'over' ? 'var(--warning)' : 'var(--primary)');
      const badgeStyle = lt.band_label === 'Push day'
        ? 'background:rgba(45,212,143,0.14);color:var(--success);'
        : (lt.band_label === 'Recovery day'
          ? 'background:rgba(245,185,66,0.14);color:var(--warning);'
          : 'background:rgba(56,189,248,0.14);color:var(--primary);');
      const tracked = Number(lt.tracked_days_7d) || 0;
      const hitText = tracked > 0 ? ` · ${lt.days_on_target_7d}/${tracked}d hit` : '';
      return {
        bandLabel: lt.band_label || 'Steady day',
        badgeStyle,
        statusColor,
        rightText: `${actual} / ${minLoad}–${maxLoad} load${hitText}`,
        targetLabel: `Target ${minLoad}–${maxLoad}`,
        scaleMax: String(Math.round(scaleMax)),
        bandLeftPct: Math.max(0, Math.min(100, (minLoad / scaleMax) * 100)),
        bandWidthPct: Math.max(4, Math.min(100, ((maxLoad - minLoad) / scaleMax) * 100)),
        markerPct: Math.max(0, Math.min(100, (actual / scaleMax) * 100)),
        ariaLabel: `Today load ${actual}, target ${minLoad} to ${maxLoad}`,
      };
    },

    dayEnergyTimeline() {
      const tl = this.today && this.today.energy_timeline;
      if (!tl || !Array.isArray(tl.events) || tl.events.length === 0) return null;
      const events = tl.events.slice(0, 8).map((ev) => {
        let timeText = '—';
        if (ev.start_hhmm && ev.end_hhmm) {
          timeText = `${ev.start_hhmm}–${ev.end_hhmm}`;
        } else if (ev.start_hhmm) {
          timeText = ev.start_hhmm;
        } else if (ev.duration_min !== null && ev.duration_min !== undefined) {
          timeText = this.fmtMinutesHM(ev.duration_min);
        }
        const imp = ev.impact;
        const impactText = imp === null || imp === undefined
          ? '—'
          : (imp > 0 ? `+${imp}` : (imp < 0 ? `−${Math.abs(imp)}` : '0'));
        const tone = ev.type === 'ACTIVITY'
          ? 'var(--primary)'
          : (imp > 0 ? 'var(--success)' : (imp < 0 ? 'var(--warning)' : 'var(--text-muted)'));
        return {
          timeText,
          label: ev.label || 'Event',
          impactText,
          tone,
        };
      });
      const dateLabel = (!tl.is_today && tl.as_of_date) ? `Showing ${this.formatShortDate(tl.as_of_date)}` : '';
      return { dateLabel, events };
    },

    sleepSchedule7d() {
      const si = this.insights && this.insights.sleep_intelligence;
      const sched = si && si.schedule_7d;
      if (!sched || !Array.isArray(sched.nights) || sched.nights.length < 3) return null;
      return {
        ...sched,
        suggestedLabel: `Bedtime ${sched.suggested_bed_start_hhmm}–${sched.suggested_bed_end_hhmm}`,
        suggestedTitle: `Based on ${sched.median_wake_hhmm} median wake & ${this.fmtMinutesHM(sched.target_sleep_min)} sleep need`,
      };
    },

    bbDriversSummary() {
      const bb = this.insights.cardio_load && this.insights.cardio_load.bb_drivers_7d;
      if (!bb || !bb.by_type) return [];
      const labels = {
        SLEEP: 'Sleep',
        ACTIVITY: 'Workouts',
        STRESS: 'Stress',
        RECOVERY: 'Rest',
        NAP: 'Naps',
      };
      const out = [];
      for (const [key, stats] of Object.entries(bb.by_type)) {
        if (!stats || stats.avg_impact === null || stats.avg_impact === undefined) continue;
        const avg = Math.round(Number(stats.avg_impact));
        const unit = key === 'SLEEP' ? '/night' : ' avg';
        const sign = avg > 0 ? '+' : (avg < 0 ? '−' : '');
        const tone = key === 'ACTIVITY'
          ? 'var(--primary)'
          : (avg > 0 ? 'var(--success)' : (avg < 0 ? 'var(--warning)' : 'var(--text-muted)'));
        out.push({
          label: labels[key] || this.formatActivityType(key.toLowerCase()),
          text: `${sign}${Math.abs(avg)}${unit}`,
          tone,
        });
      }
      return out.slice(0, 4);
    },

    sleepNeedDriverChips() {
      const si = this.insights.sleep_intelligence;
      if (!si || !Array.isArray(si.sleep_need_drivers)) return [];
      const map = {
        hrv_dip: 'Lower HRV',
        sleep_history_debt: 'Recent sleep debt',
        sleep_low_quality: 'Restless recent sleep',
        training_load: 'Recent training load',
        nap_credit: 'Daytime nap credit',
      };
      return si.sleep_need_drivers.map((k) => map[k] || this.formatActivityType(String(k)));
    },

    sleepWeakChips() {
      const si = this.insights.sleep_intelligence;
      if (!si || !Array.isArray(si.weak_components)) return [];
      const out = [];
      for (const k of si.weak_components.slice(0, 4)) {
        if (k === 'rem') {
          if (si.rem_pct !== null && si.rem_pct !== undefined && si.rem_pct < 20) {
            out.push(`Low REM (${si.rem_pct}% · norm 20–25%)`);
          } else {
            out.push('REM sleep');
          }
        } else if (k === 'deep') {
          if (si.deep_pct !== null && si.deep_pct !== undefined && si.deep_pct < 13) {
            out.push(`Low Deep (${si.deep_pct}% · norm 13–23%)`);
          } else {
            out.push('Deep sleep');
          }
        } else if (k === 'light') {
          if (si.light_pct !== null && si.light_pct !== undefined && si.light_pct > 65) {
            out.push(`Too much light (${si.light_pct}% · norm <65%)`);
          } else {
            out.push('Light sleep');
          }
        } else if (k === 'duration') {
          if (si.sleep_seconds && si.sleep_need_min) {
            out.push(`Short sleep (${this.fmtDuration(si.sleep_seconds)} vs ${this.fmtMinutesHM(si.sleep_need_min)})`);
          } else {
            out.push('Short sleep');
          }
        } else if (k === 'stress') {
          if (si.sleep_avg_stress !== null && si.sleep_avg_stress !== undefined) {
            out.push(`High overnight stress (${Math.round(si.sleep_avg_stress)})`);
          } else {
            out.push('High overnight stress');
          }
        } else if (k === 'restlessness') {
          out.push('Restless night');
        } else if (k === 'awake_count') {
          const n = si.awake_count;
          out.push(n !== null && n !== undefined ? `Frequent awakenings (${n})` : 'Frequent awakenings');
        } else {
          out.push(this.formatActivityType(String(k)));
        }
      }
      return out;
    },

    overnightHrCurve() {
      const si = this.insights && this.insights.sleep_intelligence;
      const c = si && si.hr_curve;
      if (!c || !Array.isArray(c.points) || c.points.length < 3) return null;
      const W = 1000;
      const H = 80;
      const padT = 14;
      const padB = 6;
      const innerH = H - padT - padB;
      const minBpm = Number(c.min_axis_bpm);
      const maxBpm = Number(c.max_axis_bpm);
      const span = Math.max(4, maxBpm - minBpm);

      const toX = (x) => Math.max(0, Math.min(1, Number(x))) * W;
      const toY = (bpm) => padT + (1 - (Number(bpm) - minBpm) / span) * innerH;

      const coords = c.points.map((p) => [toX(p.x), toY(p.bpm)]);
      const pointsStr = coords.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' ');
      const firstX = coords[0][0].toFixed(1);
      const lastX = coords[coords.length - 1][0].toFixed(1);
      const areaPath = `M ${firstX},${H} L ` + coords.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' L ') + ` L ${lastX},${H} Z`;

      const minX = Math.max(0, Math.min(1, Number(c.min_x)));
      const dotY = toY(c.min_bpm);
      const dotTopFrac = Math.max(0, Math.min(1, dotY / H));
      const pillAlign = minX < 0.16 ? 'left' : (minX > 0.84 ? 'right' : 'center');

      let midLabel = 'Midpoint';
      const bedMatch = /^(\d{2}):(\d{2})$/.exec(String(c.bed_time || ''));
      const wakeMatch = /^(\d{2}):(\d{2})$/.exec(String(c.wake_time || ''));
      if (bedMatch && wakeMatch) {
        const startMin = Number(bedMatch[1]) * 60 + Number(bedMatch[2]);
        let endMin = Number(wakeMatch[1]) * 60 + Number(wakeMatch[2]);
        if (endMin <= startMin) endMin += 1440;
        const midMin = Math.round((startMin + endMin) / 2) % 1440;
        const mh = String(Math.floor(midMin / 60)).padStart(2, '0');
        const mm = String(midMin % 60).padStart(2, '0');
        midLabel = `Midpoint · ${mh}:${mm}`;
      }

      const statusMap = {
        early: { label: 'Early drop', color: 'var(--success)', bg: 'rgba(45,212,143,0.16)' },
        mid: { label: 'Mid-sleep drop', color: 'var(--primary)', bg: 'rgba(56,189,248,0.16)' },
        late: { label: 'Late drop', color: 'var(--warning)', bg: 'rgba(245,185,66,0.16)' },
      };
      const st = statusMap[c.status] || statusMap.mid;
      return {
        points: pointsStr,
        areaPath,
        dotLeftPct: (minX * 100).toFixed(2),
        dotTopFrac: dotTopFrac.toFixed(4),
        pillAlign,
        minLabel: `${c.min_bpm} bpm · ${c.min_time}`,
        bedTime: c.bed_time,
        wakeTime: c.wake_time,
        midLabel,
        statusLabel: st.label,
        color: st.color,
        badgeStyle: `background:${st.bg};color:${st.color};`,
      };
    },

    headerSubtitle() {
      const d = this.today.date_iso;
      return d ? `Latest · ${d}` : 'Personal API';
    },

    freshnessText() {
      if (this.syncing) return 'Syncing…';
      if (this.meta.stale) {
        return this.meta.stale_hours !== null ? `Sync stale · ${Math.round(this.meta.stale_hours)}h` : 'No sync yet';
      }
      if (!this.meta.last_sync_ok_at) return 'Ready';
      const mins = Math.max(0, Math.round((this.nowTick - Date.parse(this.meta.last_sync_ok_at)) / 60000));
      if (mins < 1) return 'Synced just now';
      if (mins < 60) return `Last sync · ${mins}m ago`;
      return `Last sync · ${Math.round(mins / 60)}h ago`;
    },

    async triggerSync() {
      if (this.syncing) return;
      this.syncing = true;
      this.syncNotice = '';
      clearTimeout(this._syncNoticeTimer);
      try {
        const resp = await fetch('/api/sync', { method: 'POST', cache: 'no-store' });
        let data = {};
        try {
          data = await resp.json();
        } catch (_err) {
          data = {};
        }
        if (!resp.ok) {
          this.syncNotice = data.detail || `Sync failed (HTTP ${resp.status}).`;
          this._syncNoticeTimer = setTimeout(() => {
            this.syncNotice = '';
          }, 6000);
          return;
        }
        this.loadError = '';
        await this.refreshData();
      } catch (err) {
        this.syncNotice = `Sync failed: ${err.message}`;
        this._syncNoticeTimer = setTimeout(() => {
          this.syncNotice = '';
        }, 6000);
      } finally {
        this.syncing = false;
      }
    },

    fmtStepGoal(val) {
      const n = Number(val);
      if (!Number.isFinite(n) || n <= 0) return '10k';
      if (n >= 1000) {
        const k = n / 1000;
        const rounded = Math.round(k * 10) / 10;
        return `${Number.isInteger(rounded) ? rounded.toFixed(0) : rounded.toFixed(1)}k`;
      }
      return String(Math.round(n));
    },

    buildSparklinePoints(values, width = 72, height = 20) {
      const nums = (values || [])
        .map((v) => (v === null || v === undefined ? null : Number(v)))
        .filter((v) => v !== null && Number.isFinite(v));
      if (nums.length < 2) return '';
      const min = Math.min(...nums);
      const max = Math.max(...nums);
      const span = max - min || 1;
      const pad = 2;
      const innerW = width - pad * 2;
      const innerH = height - pad * 2;
      return nums
        .map((v, idx) => {
          const x = pad + (idx / (nums.length - 1)) * innerW;
          const y = pad + (1 - (v - min) / span) * innerH;
          return `${x.toFixed(1)},${y.toFixed(1)}`;
        })
        .join(' ');
    },

    activityZoneBar(a) {
      if (!a || !Array.isArray(a.hr_zones) || a.hr_zones.length === 0) return null;
      const palette = {
        1: '#38bdf8',
        2: '#2dd4bf',
        3: '#a78bfa',
        4: '#fb7185',
        5: '#f43f5e',
      };
      const active = a.hr_zones
        .filter((z) => Number(z.pct || 0) > 0)
        .sort((x, y) => Number(x.zone) - Number(y.zone));
      const total = active.reduce((acc, z) => acc + Number(z.pct || 0), 0);
      if (total <= 0) return null;
      const segments = active.map((z) => {
        const zone = Number(z.zone);
        const pct = Number(z.pct || 0);
        return {
          zone,
          label: z.label || `Z${zone}`,
          pct: Math.round(pct),
          widthPct: (pct / total) * 100,
          color: palette[zone] || '#38bdf8',
        };
      });
      const easyPct = segments.filter((s) => s.zone <= 2).reduce((acc, s) => acc + s.pct, 0);
      const hardPct = Math.max(0, 100 - easyPct);
      return {
        segments,
        breakdownText: segments.map((s) => `${s.label} ${s.pct}%`).join(' · '),
        easyHardText: `${easyPct}% Easy · ${hardPct}% Hard`,
      };
    },

    bodyBatteryPct() {
      const val = Number(this.today.body_battery_latest);
      return Number.isFinite(val) ? Math.max(0, Math.min(1, val / 100)) : 0;
    },

    bodyBatteryColor() {
      const val = Number(this.today.body_battery_latest);
      if (!Number.isFinite(val)) return 'var(--c-bb)';
      if (val >= 60) return 'var(--success)';
      if (val >= 30) return 'var(--warning)';
      return 'var(--error)';
    },

    scoreColor(score) {
      const val = Number(score);
      if (!Number.isFinite(val)) return 'var(--text-muted)';
      if (val >= 75) return 'var(--success)';
      if (val >= 60) return 'var(--warning)';
      return 'var(--error)';
    },

    bodyBatterySubline() {
      const ch = this.today.body_battery_charged;
      const dr = this.today.body_battery_drained;
      const stress = this.today.stress_avg;
      const parts = [];
      if (ch !== null && ch !== undefined) parts.push(`+${ch}`);
      if (dr !== null && dr !== undefined) parts.push(`−${Math.abs(dr)}`);
      let line = parts.length ? `${parts.join(' / ')} today` : 'No charge data';
      if (stress !== null && stress !== undefined) {
        const sNum = Number(stress);
        const stressLabel = sNum >= 45 ? 'High' : (sNum >= 35 ? 'Moderate' : 'Low');
        line += ` · Stress ${stress} · ${stressLabel}`;
      }
      return line;
    },

    ringDash(pct, r) {
      const c = 2 * Math.PI * r;
      const clamped = Math.max(0.03, Math.min(1, Number(pct) || 0));
      return `${(c * clamped).toFixed(1)} ${c.toFixed(1)}`;
    },

    isDomainAvailable(name) {
      const dc = this.insights && this.insights.data_coverage;
      if (!dc || !dc.domains) return true;
      return Boolean(dc.domains[name] && dc.domains[name].available);
    },

    isDaytimeOnly() {
      const dc = this.insights && this.insights.data_coverage;
      return Boolean(dc && dc.wear_pattern === 'daytime_only');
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
      const readySub = ready.confidence && ready.confidence !== 'high' && ready.score !== null && ready.score !== undefined
        ? (this.isDomainAvailable('sleep') ? 'partial est.' : 'daytime est.')
        : 'est./100';
      const rhr = t.resting_hr;
      const med28Rhr = b.medians_28d && b.medians_28d.resting_hr !== null && b.medians_28d.resting_hr !== undefined
        ? Number(b.medians_28d.resting_hr)
        : null;
      const rhrDelta = (rhr !== null && rhr !== undefined && med28Rhr !== null)
        ? Math.round(Number(rhr) - med28Rhr)
        : b.rhr_delta;
      const last30 = (this.snapshot.series && Array.isArray(this.snapshot.series.last_30d))
        ? this.snapshot.series.last_30d
        : [];
      const vo2Hist = (this.snapshot.series && Array.isArray(this.snapshot.series.vo2))
        ? this.snapshot.series.vo2
        : [];

      const readyWord = ready.score === null || ready.score === undefined
        ? 'Building'
        : (ready.score >= 80 ? 'Good to push' : (ready.score >= 60 ? 'Moderate' : 'Recover'));
      const recovery = [
        {
          id: 'readiness',
          label: 'Readiness',
          sub: ready.confidence && ready.confidence !== 'high' && ready.score !== null && ready.score !== undefined
            ? (this.isDomainAvailable('sleep') ? `${readyWord} · est.` : 'Daytime est.')
            : readyWord,
          center: ready.score !== null && ready.score !== undefined ? String(ready.score) : '—',
          pct: ready.score !== null && ready.score !== undefined ? ready.score / 100 : 0,
          color: this.scoreColor(ready.score),
        },
        {
          id: 'sleep',
          label: 'Sleep',
          sub: sleepSec ? this.fmtDuration(sleepSec) : 'No data',
          center: sleepScore !== null && sleepScore !== undefined ? String(sleepScore) : '—',
          pct: sleepScore !== null && sleepScore !== undefined ? sleepScore / 100 : (sleepSec ? sleepSec / 28800 : 0),
          color: this.scoreColor(sleepScore),
        },
        {
          id: 'rhr',
          label: 'Resting HR',
          noRing: true,
          unit: 'bpm',
          sub: rhrDelta !== null && rhrDelta !== undefined
            ? (Math.abs(rhrDelta) < 0.2 ? 'Normal (28d)' : `${rhrDelta > 0 ? '+' : '−'}${Math.abs(Math.round(Number(rhrDelta)))} vs 28d`)
            : '28d norm',
          subColor: rhrDelta !== null && rhrDelta !== undefined
            ? (rhrDelta <= -2 ? 'var(--success)' : (rhrDelta >= 3 ? 'var(--warning)' : ''))
            : '',
          center: rhr !== null && rhr !== undefined ? String(rhr) : '—',
          pct: 0,
          color: rhrDelta !== null && rhrDelta !== undefined && rhrDelta >= 3 ? 'var(--warning)' : 'var(--c-rhr)',
        },
      ];
      this.recoveryCards = this.isDomainAvailable('sleep')
        ? recovery
        : recovery.filter((item) => item.id !== 'sleep');

      const flGoal = t.floors_goal || 10;
      const bars = [];
      const ltToday = t.load_target;
      if (ltToday && ltToday.max_load !== null && ltToday.max_load !== undefined && Number(ltToday.max_load) > 0) {
        const lMin = Math.max(0, Number(ltToday.min_load) || 0);
        const lMax = Math.max(lMin, Number(ltToday.max_load) || 0);
        const lAct = Math.max(0, Number(ltToday.actual_load) || 0);
        const lColor = ltToday.status === 'on_target'
          ? 'var(--success)'
          : (ltToday.status === 'over' ? 'var(--warning)' : 'var(--c-load)');
        bars.push({
          id: 'load',
          label: 'Load',
          valueText: String(Math.round(lAct)),
          goalText: `${Math.round(lMin)}–${Math.round(lMax)}`,
          pct: Math.max(0, Math.min(100, lMax > 0 ? Math.round((lAct / lMax) * 100) : 0)),
          color: lColor,
        });
      }
      bars.push(
        {
          id: 'steps',
          label: 'Steps',
          valueText: t.steps !== null && t.steps !== undefined ? this.fmtK(steps) : '—',
          goalText: this.fmtStepGoal(stepGoal),
          pct: Math.max(0, Math.min(100, stepGoal > 0 ? Math.round((steps / stepGoal) * 100) : 0)),
          color: 'var(--c-steps)',
        },
        {
          id: 'active',
          label: 'Intensity',
          title: 'Garmin Intensity Minutes (moderate + 2× vigorous)',
          valueText: activeMin !== null && activeMin !== undefined ? `${activeMin}m` : '—',
          goalText: `${activeGoal}m`,
          pct: Math.max(0, Math.min(100, activeMin !== null && activeMin !== undefined ? Math.round((activeMin / activeGoal) * 100) : 0)),
          color: 'var(--c-active)',
        },
        {
          id: 'floors',
          label: 'Floors',
          valueText: floors !== null && floors !== undefined ? String(Math.round(floors)) : '—',
          goalText: String(flGoal),
          pct: Math.max(0, Math.min(100, floors !== null && floors !== undefined ? Math.round((floors / flGoal) * 100) : 0)),
          color: 'var(--c-floors)',
        },
      );
      this.activityBars = bars;
      this.dailyRings = [...this.recoveryCards];

      const w = t.weight;
      const vo2 = t.vo2_max;
      const acwr = t.acwr || {};
      const pmc = t.pmc || (this.insights && this.insights.pmc) || {};
      const hasPmc = pmc.tsb !== null && pmc.tsb !== undefined;
      const hrvDelta = b.hrv_delta_pct;
      const med28Hrv = b.medians_28d && b.medians_28d.hrv_last_night !== null && b.medians_28d.hrv_last_night !== undefined
        ? Number(b.medians_28d.hrv_last_night)
        : null;
      const hrvNightDeltaPct = (t.hrv_last_night !== null && t.hrv_last_night !== undefined && med28Hrv && med28Hrv > 0)
        ? Math.round(((Number(t.hrv_last_night) - med28Hrv) / med28Hrv) * 100)
        : (hrvDelta !== null && hrvDelta !== undefined ? Math.round(Number(hrvDelta)) : null);
      const vo2SpanCaption = (() => {
        if (vo2Hist.length < 2) return '';
        const first = Date.parse(`${vo2Hist[0].date_iso}T00:00:00`);
        const last = Date.parse(`${vo2Hist[vo2Hist.length - 1].date_iso}T00:00:00`);
        if (!Number.isFinite(first) || !Number.isFinite(last)) return `${vo2Hist.length} readings`;
        const spanDays = Math.round(Math.abs(last - first) / 86400000);
        if (spanDays >= 180) return `${Math.round(spanDays / 30)}m trend`;
        if (spanDays >= 14) return `${spanDays}d trend`;
        return `${vo2Hist.length} readings`;
      })();

      const pills = [
        {
          id: 'weight',
          label: 'Weight',
          value: w ? `${w.value.toFixed(1)} kg` : '—',
          delta: w && w.to_goal_kg !== null && w.to_goal_kg !== undefined
            ? (Math.abs(w.to_goal_kg) < 0.1 ? 'Goal reached' : `${Math.abs(w.to_goal_kg).toFixed(1)} kg to goal`)
            : (w && w.delta_30d !== null ? `${w.delta_30d > 0 ? '+' : ''}${w.delta_30d.toFixed(1)} kg · 30d` : (w ? `${w.days_ago}d ago` : 'No readings')),
          tone: (() => {
            if (!w || w.goal_kg === null || w.goal_kg === undefined) return 'var(--text-muted)';
            if (w.to_goal_kg !== null && w.to_goal_kg !== undefined && Math.abs(w.to_goal_kg) < 0.1) return 'var(--success)';
            const hasProgress = w.progress_pct !== null && w.progress_pct !== undefined && Number(w.progress_pct) > 0;
            if (hasProgress && w.delta_30d !== null && w.delta_30d !== undefined && w.to_goal_kg !== null && w.to_goal_kg !== undefined) {
              const movingTowardGoal = (w.to_goal_kg > 0 && w.delta_30d < 0) || (w.to_goal_kg < 0 && w.delta_30d > 0);
              if (movingTowardGoal && Math.abs(w.delta_30d) >= 0.3) return 'var(--success)';
            }
            return 'var(--text-muted)';
          })(),
          color: 'var(--c-weight)',
          sparkline: this.buildSparklinePoints(last30.map((r) => r.weight_kg)),
          sparklineCaption: '',
          progressPct: w && w.progress_pct !== null && w.progress_pct !== undefined ? w.progress_pct : null,
          goalLabel: w && w.goal_kg ? `Goal ${w.goal_kg.toFixed(1)}` : '',
          startLabel: w && w.start_kg ? `Start ${w.start_kg.toFixed(1)}` : '',
        },
        {
          id: 'vo2',
          label: 'VO2 max',
          value: vo2 && vo2.value !== null ? vo2.value.toFixed(1) : '—',
          delta: (() => {
            if (!vo2 || !vo2.recorded_date) return 'No readings';
            const parts = [];
            if (vo2.category) parts.push(vo2.category);
            if (vo2.days_ago > 0 || (!vo2.category && !vo2.fitness_age)) parts.push(`${vo2.days_ago}d ago`);
            if (vo2.fitness_age && !vo2.category) parts.push(`Fit age ${Math.round(vo2.fitness_age)}`);
            else if (vo2.fitness_age && vo2.days_ago === 0) parts.push(`Fit age ${Math.round(vo2.fitness_age)}`);
            return parts.join(' · ') || 'No readings';
          })(),
          tone: vo2 && vo2.category && (vo2.category === 'Good' || vo2.category === 'Excellent' || vo2.category === 'Superior')
            ? 'var(--success)'
            : 'var(--text-muted)',
          color: 'var(--c-vo2)',
          sparkline: this.buildSparklinePoints(vo2Hist.map((r) => r.value)),
          sparklineCaption: vo2SpanCaption,
        },
        {
          id: 'hrv',
          label: 'HRV',
          value: t.hrv_last_night !== null && t.hrv_last_night !== undefined ? `${Math.round(t.hrv_last_night)} ms` : '—',
          delta: t.hrv_last_night !== null && t.hrv_baseline_low !== null && t.hrv_baseline_low !== undefined
            ? (t.hrv_last_night < t.hrv_baseline_low
                ? `Below normal${hrvNightDeltaPct !== null ? ' (' + (hrvNightDeltaPct > 0 ? '+' : (hrvNightDeltaPct < 0 ? '−' : '')) + Math.abs(hrvNightDeltaPct) + '% vs 28d)' : ''}`
                : `In range${hrvNightDeltaPct !== null ? ' (' + (hrvNightDeltaPct > 0 ? '+' : (hrvNightDeltaPct < 0 ? '−' : '')) + Math.abs(hrvNightDeltaPct) + '% vs 28d)' : ''}`)
            : (hrvNightDeltaPct !== null ? `${hrvNightDeltaPct > 0 ? '+' : (hrvNightDeltaPct < 0 ? '−' : '')}${Math.abs(hrvNightDeltaPct)}% vs 28d` : (t.hrv_status || '—')),
          tone: t.hrv_last_night !== null && t.hrv_baseline_low !== null && t.hrv_baseline_low !== undefined
            ? (t.hrv_last_night < t.hrv_baseline_low ? 'var(--warning)' : 'var(--success)')
            : (hrvNightDeltaPct !== null && hrvNightDeltaPct >= 0 ? 'var(--success)' : (hrvNightDeltaPct !== null ? 'var(--warning)' : 'var(--text-muted)')),
          color: 'var(--c-hrv)',
          sparkline: this.buildSparklinePoints(last30.map((r) => r.hrv_last_night)),
          sparklineCaption: '30d nightly',
        },
        {
          id: 'load',
          label: hasPmc ? 'Training Form' : 'Load Ratio',
          value: hasPmc
            ? this.formatFormStatus(pmc.form_status)
            : (acwr.ratio !== null && acwr.ratio !== undefined ? acwr.ratio.toFixed(2) : '—'),
          delta: hasPmc
            ? (Math.abs(pmc.tsb) < 1
                ? 'Balanced (0)'
                : (pmc.tsb > 0 ? `Fresh (+${pmc.tsb})` : `Fatigued (−${Math.abs(pmc.tsb)})`))
            : this.formatAcwrStatus(acwr.status),
          tone: hasPmc
            ? this.formStatusTone(pmc.form_status)
            : (acwr.status === 'optimal' ? 'var(--success)' : (acwr.status === 'elevated' || acwr.status === 'high' ? 'var(--warning)' : 'var(--text-muted)')),
          color: hasPmc ? 'var(--primary)' : 'var(--c-load)',
          sparkline: hasPmc
            ? this.buildSparklinePoints(last30.map((r) => r.ctl))
            : this.buildSparklinePoints(last30.map((r) => r.acwr)),
          sparklineCaption: hasPmc ? '42d fitness curve' : '',
        },
      ];
      this.trendPills = this.isDomainAvailable('hrv')
        ? pills
        : pills.filter((item) => item.id !== 'hrv');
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
      const labels = dateRange.map((d) => this.formatShortDate(d));

      const makeSeries = (fn) => dateRange.map((d) => (byDate.has(d) ? fn(byDate.get(d)) : null));

      switch (this.metric) {
        case 'body_battery': {
          const bbNorm = med28.body_battery_high !== null && med28.body_battery_high !== undefined ? Math.round(med28.body_battery_high) : null;
          return {
            title: 'Body battery',
            latest: this.fmtInt(t.body_battery_latest),
            badge: `Peak ${this.fmtInt(t.body_battery_high)} · low ${this.fmtInt(t.body_battery_low)}`,
            badgeColor: 'var(--c-bb)',
            type: 'line',
            goal: bbNorm,
            goalLabel: bbNorm !== null ? `28d peak ${bbNorm}` : '',
            legend: bbNorm !== null ? `Dashed line: 28-day typical peak (${bbNorm})` : '',
            colorVar: '--c-bb',
            labels,
            values: makeSeries((r) => r.body_battery_high),
            stats: [
              { label: 'Charged', value: t.body_battery_charged !== null && t.body_battery_charged !== undefined ? `+${t.body_battery_charged}` : '—' },
              { label: 'Drained', value: t.body_battery_drained !== null && t.body_battery_drained !== undefined ? `−${Math.abs(t.body_battery_drained)}` : '—' },
              { label: 'Stress avg', value: this.fmtInt(t.stress_avg) },
              { label: '28d peak', value: bbNorm !== null ? String(bbNorm) : '—' },
            ],
            stages: [],
            factors: [],
            note: 'Daily morning peak Body Battery vs your 28-day norm (dashed line).',
          };
        }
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
          const needMin = t.sleep_need_min || 450;
          const needHours = Number((needMin / 60).toFixed(2));
          const regMin = b.sleep_regularity_std_min;
          const regLabel = regMin !== null && regMin !== undefined
            ? `±${this.fmtMinutesHM(regMin)} (${regMin <= 30 ? 'Steady' : (regMin <= 60 ? 'Variable' : 'Irregular')})`
            : '—';
          return {
            title: 'Sleep',
            unit: 'h',
            latest: this.fmtDuration(t.sleep_seconds),
            badge: t.sleep_score !== null && t.sleep_score !== undefined ? `Score ${t.sleep_score}` : '',
            badgeColor: 'var(--c-sleep)',
            type: 'line',
            goal: needHours,
            goalLabel: t.sleep_need_min ? `Need ${this.fmtMinutesHM(t.sleep_need_min)}` : 'Target 7h 30m',
            legend: t.sleep_need_min ? `Dashed line: last night's Sleep Need (${this.fmtMinutesHM(t.sleep_need_min)})` : 'Dashed line: 7h 30m target',
            colorVar: '--c-sleep',
            labels,
            values: makeSeries((r) => (r.sleep_seconds !== null && r.sleep_seconds !== undefined ? Number((r.sleep_seconds / 3600).toFixed(2)) : null)),
            stats: [
              { label: 'Deep', value: this.fmtDuration(t.deep_sleep_seconds) },
              { label: 'REM', value: this.fmtDuration(t.rem_sleep_seconds) },
              { label: 'vs 28d avg', value: this.fmtSignedMin(b.sleep_delta_min) },
              { label: 'Bedtime shift', value: regLabel },
            ],
            stages,
            factors: [],
            note: 'Hours slept per night vs your personal Sleep Need (dashed line).',
          };
        }
        case 'active': {
          const goal = Math.max(15, Math.round((t.intensity_goal_min || 150) / 7));
          return {
            title: 'Active Minutes',
            unit: 'min',
            latest: t.active_minutes !== null && t.active_minutes !== undefined ? `${t.active_minutes} min` : '—',
            badge: `Goal ${goal}m / day`,
            badgeColor: 'var(--c-active)',
            type: 'bar',
            goal,
            goalLabel: `Goal ${goal}m`,
            legend: 'Dashed line: daily target · Outlined bar: today (in progress)',
            dateRange,
            colorVar: '--c-active',
            labels,
            values: makeSeries((r) => r.active_minutes),
            stats: [
              { label: 'Moderate', value: t.intensity_moderate_min !== null && t.intensity_moderate_min !== undefined ? `${t.intensity_moderate_min}m` : '—' },
              { label: 'Vigorous', value: t.intensity_vigorous_min !== null && t.intensity_vigorous_min !== undefined ? `${t.intensity_vigorous_min}m (×2)` : '—' },
              { label: 'Weekly goal', value: `${this.fmtMinutesHM(t.intensity_goal_min || 150)}` },
              { label: 'Active kcal', value: this.fmtInt(t.active_kcal) },
            ],
            stages: [],
            factors: [],
            note: 'Vigorous minutes count double toward Garmin’s weekly intensity goal.',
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
            goalLabel: `Goal ${flGoal}`,
            legend: 'Dashed line: daily goal · Outlined bar: today (in progress)',
            dateRange,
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
          const values = makeSeries((row) => row.readiness_est);
          const validVals = values.filter((v) => v !== null && v !== undefined).map(Number);
          const avgReady = validVals.length > 0
            ? Math.round(validVals.reduce((acc, v) => acc + v, 0) / validVals.length)
            : null;
          const minVal = validVals.length > 0 ? Math.min(...validVals) : 40;
          const yMin = Math.max(0, Math.min(40, Math.floor((minVal - 5) / 10) * 10));
          const factorDetail = (name, score) => {
            if (name === 'Sleep score & duration' && t.sleep_seconds) {
              const base = med28.sleep_seconds ? ` (vs ${this.fmtDuration(med28.sleep_seconds)})` : '';
              return `Sleep · ${this.fmtDuration(t.sleep_seconds)}${base}`;
            }
            if (name === 'HRV vs 28d baseline' && t.hrv_last_night !== null && t.hrv_last_night !== undefined) {
              const base = med28.hrv_last_night ? ` (vs ${Math.round(med28.hrv_last_night)} ms)` : '';
              return `HRV · ${Math.round(t.hrv_last_night)} ms${base}`;
            }
            if (name === 'Resting HR vs 28d' && t.resting_hr !== null && t.resting_hr !== undefined) {
              const base = med28.resting_hr ? ` (vs ${Math.round(med28.resting_hr)} bpm)` : '';
              return `Resting HR · ${t.resting_hr} bpm${base}`;
            }
            if (name === 'Body Battery & stress') {
              const parts = [];
              if (t.body_battery_latest !== null && t.body_battery_latest !== undefined) parts.push(`Body Battery ${Math.round(t.body_battery_latest)}`);
              if (t.stress_avg !== null && t.stress_avg !== undefined) parts.push(`stress ${Math.round(t.stress_avg)}`);
              return parts.length ? parts.join(' · ') : name;
            }
            if (name === '3d training load' && score !== null && score !== undefined) {
              const s = Number(score);
              const loadWord = s >= 85 ? 'Light' : (s >= 60 ? 'Moderate' : 'Heavy');
              return `3d training load · ${loadWord}`;
            }
            return name;
          };
          const factors = [...(r.factors || [])]
            .sort((a, b) => Number(a.score) - Number(b.score))
            .map((f) => ({
              ...f,
              displayName: factorDetail(f.name, f.score),
              color: this.scoreColor(f.score),
            }));
          let readyNote = '';
          if (r.confidence && r.confidence !== 'high' && Array.isArray(r.missing_factors) && r.missing_factors.length > 0) {
            const prefix = this.isDomainAvailable('sleep') ? 'Partial estimate' : 'Daytime estimate';
            readyNote = `${prefix} (missing: ${r.missing_factors.join(', ')}).`;
          }
          return {
            title: 'Readiness (est.)',
            seriesLabel: 'Readiness',
            latest: r.score !== null && r.score !== undefined ? `${r.score} / 100` : '—',
            badge: r.label || 'Proxy estimate',
            badgeColor: this.scoreColor(r.score),
            type: 'line',
            colorVar: '--c-ready',
            yMin,
            yMax: 100,
            targetBand: { min: 75, max: 100, label: 'Optimal 75–100' },
            goal: avgReady,
            goalLabel: avgReady !== null ? `Avg ${avgReady}` : '',
            goalAlign: 'top',
            legend: '',
            labels,
            values,
            stats: [],
            stages: [],
            factors,
            note: readyNote,
          };
        }
        case 'rhr': {
          const rhrBase = med28.resting_hr !== null && med28.resting_hr !== undefined ? Number(med28.resting_hr) : null;
          const rhrDiff = (t.resting_hr !== null && t.resting_hr !== undefined && rhrBase !== null)
            ? Math.round(Number(t.resting_hr) - rhrBase)
            : b.rhr_delta;
          return {
            title: 'Resting HR',
            unit: 'bpm',
            latest: t.resting_hr !== null && t.resting_hr !== undefined ? `${t.resting_hr} bpm` : '—',
            badge: rhrDiff !== null && rhrDiff !== undefined
              ? (rhrDiff > 0 ? `+${rhrDiff} vs 28d` : (rhrDiff < 0 ? `−${Math.abs(rhrDiff)} vs 28d` : '0 vs 28d'))
              : '',
            badgeColor: rhrDiff !== null && rhrDiff !== undefined && rhrDiff <= 0 ? 'var(--success)' : 'var(--warning)',
            type: 'line',
            goal: rhrBase,
            goalLabel: rhrBase !== null ? `28d norm ${Math.round(rhrBase)} bpm` : '',
            legend: rhrBase !== null ? `Dashed line: 28-day norm (${Math.round(rhrBase)} bpm)` : '',
            colorVar: '--c-rhr',
            labels,
            values: makeSeries((r) => r.resting_hr),
            stats: [
              { label: '28d norm', value: rhrBase !== null ? `${rhrBase} bpm` : '—' },
              { label: 'Min today', value: t.min_hr ? `${t.min_hr} bpm` : '—' },
              { label: 'Max today', value: t.max_hr ? `${t.max_hr} bpm` : '—' },
              { label: 'SpO2 avg', value: t.spo2_avg ? `${Number(t.spo2_avg).toFixed(1)}%` : '—' },
            ],
            stages: [],
            factors: [],
            note: 'Lower or steady resting heart rate vs your 28-day norm (dashed line) reflects better recovery.',
          };
        }
        case 'weight': {
          const w = t.weight || {};
          const byWeightDate = new Map(weightRows.map((r) => [r.date_iso, r]));
          const weightVals = dateRange.map((d) => (byWeightDate.has(d) ? byWeightDate.get(d).weight_kg : null));
          const emaValues = dateRange.map((d) => (byWeightDate.has(d) ? byWeightDate.get(d).weight_ema : null));
          const hasEma = emaValues.some((v) => v !== null && v !== undefined);
          const toGoalBadge = w.to_goal_kg !== null && w.to_goal_kg !== undefined
            ? (Math.abs(w.to_goal_kg) < 0.1 ? 'Goal reached' : `${Math.abs(w.to_goal_kg).toFixed(1)} kg to goal`)
            : (w.delta_30d !== null && w.delta_30d !== undefined ? `${w.delta_30d > 0 ? '+' : ''}${w.delta_30d.toFixed(1)} kg · 30d` : '');
          const kcalDelta = w.implied_daily_kcal_delta;
          const etaText = this.fmtWeightEta(w);
          let kcalSub = kcalDelta !== null && kcalDelta !== undefined
            ? (Math.abs(kcalDelta) < 100
                ? 'Near maintenance'
                : `~${kcalDelta > 0 ? '+' : ''}${kcalDelta} kcal/d est.`)
            : '';
          if (kcalSub === 'Near maintenance' && etaText === 'Near maintenance') {
            kcalSub = '';
          }
          return {
            title: 'Weight',
            unit: 'kg',
            latest: t.weight ? `${w.value.toFixed(1)} kg` : '—',
            badge: toGoalBadge,
            badgeColor: 'var(--c-weight)',
            type: 'line',
            pointsOnly: true,
            noFill: true,
            trendSeries: hasEma ? emaValues : null,
            trendLabel: 'Trend (smoothed)',
            legend: '',
            colorVar: '--c-weight',
            labels,
            values: weightVals,
            stats: [
              { label: 'Smoothed trend', value: w.ema_kg !== null && w.ema_kg !== undefined ? `${w.ema_kg.toFixed(1)} kg` : '—' },
              {
                label: 'Weekly pace',
                value: w.weekly_rate_kg !== null && w.weekly_rate_kg !== undefined
                  ? `${w.weekly_rate_kg > 0 ? '+' : ''}${w.weekly_rate_kg.toFixed(2)} kg/wk`
                  : '—',
              },
              {
                label: 'Daily burn (7d)',
                value: w.tdee_7d_median
                  ? `${Math.round(w.tdee_7d_median).toLocaleString()} kcal`
                  : (w.bmr_est_kcal ? `~${Math.round(w.bmr_est_kcal).toLocaleString()} kcal` : '—'),
                sub: w.tdee_7d_median ? kcalSub : (w.bmr_est_kcal ? 'BMR est. (Mifflin)' : kcalSub),
              },
              {
                label: 'Goal pace',
                value: etaText,
              },
            ],
            stages: [],
            factors: [],
            note: w.days_ago !== null && w.days_ago !== undefined && w.days_ago >= 5
              ? `Last weigh-in ${w.days_ago}d ago · calendar axis shows gaps.`
              : '',
          };
        }
        case 'vo2': {
          const vo2Rows = trend.vo2_max || [];
          const vo2 = t.vo2_max;
          return {
            title: 'VO2 max',
            unit: 'ml/kg/min',
            latest: vo2 && vo2.value !== null ? vo2.value.toFixed(1) : '—',
            badge: vo2 && vo2.category
              ? vo2.category
              : (vo2 && vo2.recorded_date ? `Updated ${vo2.days_ago}d ago` : 'Sparse readings'),
            badgeColor: 'var(--c-vo2)',
            type: 'line',
            colorVar: '--c-vo2',
            sparse: true,
            labels: vo2Rows.map((r) => this.formatShortDate(r.date_iso || '')),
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
          const nightlyVals = makeSeries((r) => r.hrv_last_night);
          const weeklyLine = makeSeries((r) => r.hrv_weekly_avg);
          const hasBand = blLow.some((v) => v !== null && v !== undefined) && blHigh.some((v) => v !== null && v !== undefined);
          const hasWeekly = weeklyLine.some((v) => v !== null && v !== undefined);
          const hrvLow = t.hrv_baseline_low;
          const hrvHigh = t.hrv_baseline_upper;
          const hrvCur = t.hrv_last_night;
          const isBelow = hrvCur !== null && hrvCur !== undefined && hrvLow !== null && hrvLow !== undefined && hrvCur < hrvLow;
          const actionHint = hrvCur !== null && hrvCur !== undefined && hrvLow !== null && hrvLow !== undefined
            ? (isBelow ? 'Below range · last night' : 'Balanced · last night')
            : (t.hrv_status || '');
          const med28Hrv = med28.hrv_last_night;
          let vs28Text = '—';
          if (hrvCur !== null && hrvCur !== undefined && med28Hrv !== null && med28Hrv !== undefined) {
            const diffRaw = Number(hrvCur) - Number(med28Hrv);
            const diffMs = Math.round(diffRaw);
            const pct = Number(med28Hrv) > 0 ? Math.round((diffRaw / Number(med28Hrv)) * 100) : null;
            const pctStr = pct !== null ? ` (${pct > 0 ? '+' : (pct < 0 ? '−' : '')}${Math.abs(pct)}%)` : '';
            vs28Text = `${diffMs > 0 ? '+' : (diffMs < 0 ? '−' : '')}${Math.abs(diffMs)} ms${pctStr}`;
          }
          const pointColors = nightlyVals.map((v, idx) => {
            const lo = blLow[idx];
            if (v !== null && v !== undefined && lo !== null && lo !== undefined && Number(v) < Number(lo)) {
              return '#f5b942';
            }
            return 'rgba(167, 139, 250, 0.72)';
          });
          const hrvAll = [...nightlyVals, ...weeklyLine, ...blLow, ...blHigh]
            .filter((v) => v !== null && v !== undefined && Number.isFinite(Number(v)))
            .map(Number);
          let hrvYMin;
          let hrvYMax;
          if (hrvAll.length > 0) {
            hrvYMin = Math.max(0, Math.floor((Math.min(...hrvAll) - 2) / 5) * 5);
            hrvYMax = Math.ceil((Math.max(...hrvAll) + 2) / 5) * 5;
            if (hrvYMax <= hrvYMin) hrvYMax = hrvYMin + 10;
          }
          return {
            title: 'HRV Night Avg',
            seriesLabel: 'Night avg',
            unit: 'ms',
            latest: hrvCur !== null && hrvCur !== undefined ? `${Math.round(hrvCur)} ms` : '—',
            badge: actionHint,
            badgeColor: isBelow ? 'var(--warning)' : 'var(--success)',
            type: 'line',
            colorVar: '--c-hrv',
            pointsOnly: true,
            noFill: true,
            pointColors,
            trendSeries: hasWeekly ? weeklyLine : null,
            trendLabel: '7d avg',
            labels,
            values: nightlyVals,
            bandLow: hasBand ? blLow : null,
            bandHigh: hasBand ? blHigh : null,
            yMin: hrvYMin,
            yMax: hrvYMax,
            yMaxTicks: 5,
            legend: '',
            legendItems: [
              { kind: 'dot', color: 'rgba(167, 139, 250, 0.85)', label: 'Nightly' },
              { kind: 'dot', color: '#f5b942', label: 'Below' },
              { kind: 'line', color: 'var(--c-hrv)', label: '7d avg' },
              { kind: 'band', color: 'var(--success)', label: 'Corridor' },
            ],
            stats: [
              { label: 'Corridor', value: hrvLow && hrvHigh ? `${Math.round(hrvLow)}–${Math.round(hrvHigh)} ms` : '—' },
              { label: '7d weekly', value: t.hrv_weekly_avg ? `${Number(t.hrv_weekly_avg).toFixed(1).replace(/\.0$/, '')} ms` : '—' },
              { label: '28d median', value: med28Hrv ? `${Math.round(med28Hrv)} ms` : '—' },
              { label: 'Night vs 28d', value: vs28Text },
            ],
            stages: [],
            factors: [],
            note: isBelow
              ? 'Last night dipped below your personal corridor — consider easing load.'
              : '',
          };
        }
        case 'load': {
          const acwr = t.acwr || {};
          const pmc = t.pmc || (this.insights && this.insights.pmc) || {};
          const hasPmcHistory = (pmc.ctl !== null && pmc.ctl !== undefined) || (pmc.atl !== null && pmc.atl !== undefined);
          if (this.loadChartMode !== 'acwr' && hasPmcHistory) {
            const rampHint = this.formatRampHint(pmc);
            const rampText = pmc.ramp_rate_pct !== null && pmc.ramp_rate_pct !== undefined
              ? `${pmc.ramp_rate_pct > 0 ? '+' : ''}${Math.round(pmc.ramp_rate_pct)}%/wk`
              : (pmc.ramp_rate_7d !== null && pmc.ramp_rate_7d !== undefined
                  ? `${pmc.ramp_rate_7d > 0 ? '+' : ''}${pmc.ramp_rate_7d}/wk`
                  : '—');
            const freshnessText = pmc.tsb !== null && pmc.tsb !== undefined
              ? `${pmc.tsb > 0 ? '+' : ''}${pmc.tsb}`
              : '—';
            const hasCtl = pmc.ctl !== null && pmc.ctl !== undefined;
            const ctlSeries = makeSeries((r) => r.ctl);
            const atlSeries = makeSeries((r) => r.atl);
            return {
              title: 'Training Form',
              seriesLabel: 'Fitness (42d)',
              latest: this.formatFormStatus(pmc.form_status),
              badge: '',
              badgeColor: this.formStatusTone(pmc.form_status),
              type: 'line',
              colorVar: '--primary',
              noFill: true,
              secondarySeries: hasCtl ? atlSeries : null,
              secondaryLabel: 'Fatigue (7d)',
              secondaryColor: cssVar('--warning') || '#f5b942',
              betweenFill: hasCtl,
              legend: hasCtl
                ? 'Blue: Fitness (42d) · Amber dashed: Fatigue (7d) · Shaded amber when building fatigue'
                : 'Fatigue (7d) curve building until 28 days of history are available',
              labels,
              values: hasCtl ? ctlSeries : atlSeries,
              emptyMessage: 'Needs at least 7 days of activity history to build Training Form.',
              stats: [
                { label: 'Fitness (42d)', value: hasCtl ? String(pmc.ctl) : '—' },
                { label: 'Fatigue (7d)', value: pmc.atl !== null && pmc.atl !== undefined ? String(pmc.atl) : '—' },
                { label: 'Freshness', value: freshnessText },
                { label: 'Weekly build', value: rampText, sub: rampHint },
              ],
              stages: [],
              factors: [],
              note: [this.formStatusNote(pmc), this.loadDivergenceNote(pmc, acwr)].filter(Boolean).join(' '),
            };
          }
          const insufficient = !acwr.status || acwr.status === 'insufficient_data';
          const acwrBadgeColor = acwr.status === 'optimal'
            ? 'var(--success)'
            : (acwr.status === 'elevated'
              ? 'var(--warning)'
              : (acwr.status === 'high' ? 'var(--error)' : 'var(--text-muted)'));
          return {
            title: 'Load Ratio',
            latest: acwr.ratio !== null && acwr.ratio !== undefined ? acwr.ratio.toFixed(2) : '—',
            badge: this.formatAcwrStatus(acwr.status),
            badgeColor: acwrBadgeColor,
            type: 'line',
            colorVar: '--c-load',
            targetBand: { min: 0.8, max: 1.3, label: 'Optimal 0.8–1.3' },
            legend: 'Green band: optimal training load ratio (0.8–1.3)',
            labels,
            values: makeSeries((r) => r.acwr),
            emptyMessage: insufficient ? 'Needs at least 14 days of activity history to calculate Load Ratio.' : '',
            stats: [
              { label: 'Last 7d load', value: acwr.acute_7d !== undefined ? String(acwr.acute_7d) : '—' },
              { label: 'Weekly avg (28d)', value: insufficient ? '—' : (acwr.chronic_28d_weekly !== undefined ? String(acwr.chronic_28d_weekly) : '—') },
              { label: 'Safe zone', value: '0.8 – 1.3' },
              { label: 'Status', value: insufficient ? 'Building' : (acwr.status ? acwr.status.charAt(0).toUpperCase() + acwr.status.slice(1) : '—') },
            ],
            stages: [],
            factors: [],
            note: ['Green shaded band (0.8–1.3) is the sweet spot: enough load to build fitness without overloading.', this.loadDivergenceNote(pmc, acwr)].filter(Boolean).join(' '),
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
            goalLabel: hasGoalSeries ? '' : `Auto Goal ${this.fmtStepGoal(t.step_goal || 10000)}`,
            goalSeries: hasGoalSeries ? goalSeries : null,
            legend: 'Dashed line: Garmin adaptive Auto Goal · Outlined bar: today (in progress)',
            dateRange,
            colorVar: '--c-steps',
            labels,
            values,
            stats: [
              { label: 'Auto Goal', value: this.fmtInt(t.step_goal || 10000) },
              { label: 'Distance', value: this.fmtDistance(t.distance_m) },
              { label: 'Goal hit', value: goalTotal > 0 ? `${goalHits}/${goalTotal}d` : '—' },
              { label: `${this.range} avg`, value: rangeAvg !== null && rangeAvg !== undefined ? Math.round(rangeAvg).toLocaleString() : '—' },
            ],
            stages: [],
            factors: [],
            note: 'Garmin Auto Goal adjusts daily based on your recent step history.',
          };
        }
      }
    },

    updateSpotlightState() {
      const cfg = this.buildMetricConfig();
      const nonNullCount = (cfg.values || []).filter((v) => v !== null && v !== undefined).length;
      const overnightUnavailable =
        (this.metric === 'sleep' && !this.isDomainAvailable('sleep'))
        || (this.metric === 'hrv' && !this.isDomainAvailable('hrv'));
      this.spotlight = {
        ...cfg,
        hasData: nonNullCount > 0,
        emptyMessage: nonNullCount === 0
          ? (
              this.trendsError
              || (overnightUnavailable ? 'Not tracked — requires wearing watch overnight.' : '')
              || cfg.emptyMessage
              || (this.range === '7d' ? 'No readings in last 7d — try 30d or 90d.' : 'No readings recorded in this range.')
            )
          : '',
      };
    },

    drawSpotlight(animate = true, retried = false) {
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

      let needsRetry = false;
      for (const [key, canvas] of targets) {
        const box = canvas ? canvas.closest('.spotlight') : null;
        const isHidden = !canvas || !box || getComputedStyle(box).display === 'none';
        if (isHidden) {
          if (_charts[key]) {
            _charts[key].destroy();
            _charts[key] = null;
          }
          continue;
        }
        if (canvas.getBoundingClientRect().width === 0) {
          needsRetry = true;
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
        const todayIso = localTodayIso();
        const isLastPartialToday = cfg.type === 'bar'
          && Array.isArray(cfg.dateRange)
          && lastNonNullIdx >= 0
          && cfg.dateRange[lastNonNullIdx] === todayIso;
        const baseRadius = values.length > 35 ? 2 : 3.5;

        const dataset = cfg.type === 'bar'
          ? {
              label: cfg.title,
              order: 1,
              data: values,
              borderRadius: 6,
              borderSkipped: false,
              maxBarThickness: 34,
              borderWidth: values.map((_v, i) => (isLastPartialToday && i === lastNonNullIdx ? 2 : 0)),
              borderColor: values.map((_v, i) => (isLastPartialToday && i === lastNonNullIdx ? accent : 'transparent')),
              backgroundColor(context) {
                const { chart, dataIndex } = context;
                const area = chart.chartArea;
                if (!area) return hexToRgba(accent, 0.7);
                const isLast = dataIndex === lastNonNullIdx;
                const isPartial = isLastPartialToday && isLast;
                const grad = chart.ctx.createLinearGradient(0, area.top, 0, area.bottom);
                grad.addColorStop(0, hexToRgba(accent, isPartial ? 0.42 : (isLast ? 1.0 : 0.58)));
                grad.addColorStop(1, hexToRgba(accent, isPartial ? 0.14 : (isLast ? 0.65 : 0.16)));
                return grad;
              },
            }
          : {
              label: cfg.seriesLabel || cfg.title,
              order: 1,
              clip: false,
              data: values,
              showLine: !cfg.pointsOnly,
              borderColor: cfg.trendSeries ? hexToRgba(accent, 0.55) : accent,
              borderWidth: cfg.pointsOnly ? 0 : (cfg.trendSeries ? 1.5 : 2.5),
              borderDash: cfg.sparse ? [4, 4] : [],
              backgroundColor: (cfg.sparse || cfg.noFill) ? 'transparent' : hexToRgba(accent, 0.16),
              fill: !(cfg.sparse || cfg.noFill),
              cubicInterpolationMode: 'monotone',
              tension: 0.3,
              spanGaps: Boolean(cfg.sparse),
              segment: cfg.sparse
                ? { borderDash: (ctx) => (ctx.p0.skip || ctx.p1.skip ? [4, 4] : undefined) }
                : undefined,
              pointRadius: values.map((v, i) => (v === null || v === undefined ? 0 : (i === lastNonNullIdx ? 4.5 : (cfg.pointsOnly ? 3.8 : baseRadius)))),
              pointHoverRadius: 6.5,
              pointHoverBorderWidth: 2,
              pointHoverBorderColor: cssVar('--card') || '#161822',
              pointHoverBackgroundColor: Array.isArray(cfg.pointColors) ? cfg.pointColors : accent,
              pointBackgroundColor: Array.isArray(cfg.pointColors) ? cfg.pointColors : accent,
              pointBorderWidth: 0,
            };

        const datasets = [dataset];
        if (Array.isArray(cfg.trendSeries) && cfg.trendSeries.some((v) => v !== null && v !== undefined)) {
          datasets.push({
            type: 'line',
            label: cfg.trendLabel || 'Trend',
            order: 0,
            clip: false,
            data: cfg.trendSeries,
            borderColor: accent,
            borderWidth: 2.5,
            fill: false,
            cubicInterpolationMode: 'monotone',
            tension: 0.35,
            spanGaps: true,
            segment: {
              borderDash: (ctx) => (ctx.p0.skip || ctx.p1.skip ? [4, 4] : undefined),
            },
            pointRadius: 0,
            pointHoverRadius: 3.5,
            pointBackgroundColor: accent,
          });
        }
        if (Array.isArray(cfg.secondarySeries) && cfg.secondarySeries.some((v) => v !== null && v !== undefined)) {
          datasets.push({
            type: 'line',
            label: cfg.secondaryLabel || 'Fatigue',
            order: 0,
            clip: false,
            data: cfg.secondarySeries,
            borderColor: cfg.secondaryColor || '#f5b942',
            borderWidth: 2,
            borderDash: [5, 4],
            fill: cfg.betweenFill
              ? {
                  target: 0,
                  above: 'rgba(245, 185, 66, 0.18)',
                  below: 'rgba(56, 189, 248, 0.14)',
                }
              : false,
            cubicInterpolationMode: 'monotone',
            tension: 0.3,
            spanGaps: true,
            segment: {
              borderDash: (ctx) => (ctx.p0.skip || ctx.p1.skip ? [4, 4] : undefined),
            },
            pointRadius: 0,
            pointHoverRadius: 3.5,
            pointBackgroundColor: cfg.secondaryColor || '#f5b942',
          });
        }
        const cardBg = cssVar('--card') || '#161822';
        const successCol = cssVar('--success') || '#2dd48f';
        const numericRefs = values.filter((v) => v !== null && v !== undefined && Number.isFinite(Number(v))).map(Number);
        if (cfg.goal !== null && cfg.goal !== undefined && Number.isFinite(Number(cfg.goal))) {
          numericRefs.push(Number(cfg.goal));
        }
        if (cfg.targetBand) {
          numericRefs.push(Number(cfg.targetBand.min), Number(cfg.targetBand.max));
        }
        let suggestedMin;
        let suggestedMax;
        if (cfg.type !== 'bar' && numericRefs.length > 0 && (cfg.goal !== null && cfg.goal !== undefined || cfg.targetBand)) {
          const minRef = Math.min(...numericRefs);
          const maxRef = Math.max(...numericRefs);
          const span = maxRef - minRef;
          const pad = Math.max(cfg.targetBand ? 0.12 : 0.5, span * 0.1);
          suggestedMin = minRef - pad;
          suggestedMax = maxRef + pad;
          if (cfg.targetBand && suggestedMin < 0) suggestedMin = 0;
        }
        if (Array.isArray(cfg.bandLow) && Array.isArray(cfg.bandHigh)) {
          const greenBand = cssVar('--success') || '#2dd48f';
          datasets.push({
            type: 'line',
            label: 'Balanced low',
            order: 3,
            data: cfg.bandLow,
            borderColor: hexToRgba(greenBand, 0.55),
            borderWidth: 1,
            borderDash: [4, 4],
            fill: false,
            cubicInterpolationMode: 'monotone',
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
            borderColor: hexToRgba(greenBand, 0.55),
            borderWidth: 1,
            borderDash: [4, 4],
            backgroundColor: hexToRgba(greenBand, 0.20),
            fill: '-1',
            cubicInterpolationMode: 'monotone',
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
            cubicInterpolationMode: 'monotone',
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
            layout: { padding: { left: 6, right: 6, top: 10, bottom: 4 } },
            plugins: {
              legend: { display: false },
              tooltip: {
                enabled: true,
                backgroundColor: cssVar('--card-elev') || '#1d202e',
                borderColor: borderCol,
                borderWidth: 1,
                titleColor: cssVar('--text'),
                bodyColor: cssVar('--text'),
                displayColors: datasets.length > 1,
                usePointStyle: true,
                boxWidth: 8,
                boxHeight: 8,
                boxPadding: 5,
                padding: 10,
                cornerRadius: 8,
                titleFont: { size: 12, weight: '700' },
                bodyFont: { size: 12, weight: '500' },
                filter(item) {
                  return item.dataset.label !== 'Balanced low';
                },
                itemSort(a, b) {
                  const rank = (lbl) => {
                    if (lbl === 'Night avg') return 0;
                    if (lbl === '7d avg') return 1;
                    if (lbl === 'Balanced upper') return 2;
                    return 3;
                  };
                  return rank(a.dataset.label) - rank(b.dataset.label);
                },
                callbacks: {
                  title(items) {
                    if (!items || !items.length) return '';
                    const idx = items[0].dataIndex;
                    const base = items[0].label || '';
                    if (isLastPartialToday && idx === lastNonNullIdx) return `${base} (today · in progress)`;
                    if (Array.isArray(cfg.bandLow) && Array.isArray(cfg.bandHigh)) {
                      const lo = cfg.bandLow[idx];
                      const hi = cfg.bandHigh[idx];
                      const weekly = Array.isArray(cfg.trendSeries) ? cfg.trendSeries[idx] : null;
                      const night = Array.isArray(cfg.values) ? cfg.values[idx] : null;
                      if (lo !== null && lo !== undefined && hi !== null && hi !== undefined) {
                        if (weekly !== null && weekly !== undefined && Number(weekly) < Number(lo)) {
                          return `${base} · Unbalanced`;
                        }
                        if (weekly !== null && weekly !== undefined && Number(weekly) > Number(hi)) {
                          return `${base} · Above`;
                        }
                        if (night !== null && night !== undefined && Number(night) < Number(lo)) {
                          return `${base} · Night dip`;
                        }
                        if ((weekly !== null && weekly !== undefined) || (night !== null && night !== undefined)) {
                          return `${base} · Balanced`;
                        }
                      }
                    }
                    return base;
                  },
                  label(item) {
                    const unitSuffix = cfg.unit ? ` ${cfg.unit}` : '';
                    if (item.dataset.label === 'Balanced upper' && Array.isArray(cfg.bandLow)) {
                      const lo = cfg.bandLow[item.dataIndex];
                      const hi = item.parsed ? item.parsed.y : null;
                      if (hi === null || hi === undefined) return '';
                      return (lo !== null && lo !== undefined)
                        ? `Corridor: ${Math.round(lo)}–${Math.round(hi)}${unitSuffix}`
                        : `Corridor: ${Math.round(hi)}${unitSuffix}`;
                    }
                    const rawVal = String(item.formattedValue ?? '');
                    const withUnit = unitSuffix && !rawVal.endsWith(unitSuffix) ? `${rawVal}${unitSuffix}` : rawVal;
                    return `${item.dataset.label}: ${withUnit}`;
                  },
                  labelColor(item) {
                    if (item.dataset.label === 'Balanced upper') {
                      return { borderColor: successCol, backgroundColor: successCol };
                    }
                    if (Array.isArray(cfg.pointColors) && item.datasetIndex === 0) {
                      const ptColor = cfg.pointColors[item.dataIndex] || accent;
                      return { borderColor: ptColor, backgroundColor: ptColor };
                    }
                    const dsColor = (typeof item.dataset.borderColor === 'string' && item.dataset.borderColor !== 'transparent')
                      ? item.dataset.borderColor
                      : (typeof item.dataset.backgroundColor === 'string' ? item.dataset.backgroundColor : accent);
                    return { borderColor: dsColor, backgroundColor: dsColor };
                  },
                },
              },
              referenceOverlay: {
                crosshairColor: hexToRgba(textMuted, 0.5),
                value: cfg.goal !== undefined ? cfg.goal : null,
                label: cfg.goalLabel || '',
                align: cfg.goalAlign || 'left',
                color: cfg.goalColor || hexToRgba(textMuted, 0.78),
                labelColor: cfg.goalColor || textMuted,
                labelBg: hexToRgba(cardBg, 0.88),
                targetBand: cfg.targetBand
                  ? {
                      ...cfg.targetBand,
                      color: hexToRgba(successCol, 0.14),
                      borderColor: hexToRgba(successCol, 0.42),
                      labelColor: successCol,
                      labelBg: hexToRgba(cardBg, 0.85),
                    }
                  : null,
              },
            },
            scales: {
              x: {
                grid: { display: false },
                border: { display: false },
                ticks: {
                  color: cssVar('--text-body'),
                  font: { size: 12, weight: '600' },
                  maxTicksLimit: 7,
                  maxRotation: 0,
                },
              },
              y: {
                position: 'right',
                beginAtZero: cfg.type === 'bar',
                grace: (cfg.type !== 'bar' && cfg.yMax === undefined) ? '10%' : undefined,
                min: cfg.yMin !== undefined ? cfg.yMin : undefined,
                max: cfg.yMax !== undefined ? cfg.yMax : undefined,
                suggestedMin: cfg.yMin !== undefined ? undefined : suggestedMin,
                suggestedMax: cfg.yMax !== undefined ? undefined : suggestedMax,
                grid: { color: borderCol, tickLength: 0 },
                border: { display: false, dash: [3, 4] },
                ticks: {
                  color: cssVar('--text-body'),
                  font: { size: 12, weight: '600' },
                  maxTicksLimit: cfg.yMaxTicks || 4,
                  padding: 8,
                  callback: (val) => {
                    const n = Number(val);
                    if (!Number.isFinite(n)) return val;
                    if (Math.abs(n) >= 1000) return `${Math.round(n / 1000)}k`;
                    return Math.abs(n - Math.round(n)) < 1e-6 ? String(Math.round(n)) : Number(n.toFixed(1)).toString();
                  },
                },
              },
            },
          },
        });
      }
      if (needsRetry && !retried) {
        requestAnimationFrame(() => this.drawSpotlight(animate, true));
      }
    },

    setInsightSection(section) {
      this.insightSection = section;
      this.insightHelpOpen = false;
    },

    _pickInitialInsightSection() {
      const hs = this.insights.health_signals;
      if (hs && hs.anomaly_count > 0) return 'vitals';
      const sleepAvail = this.isDomainAvailable('sleep');
      const si = this.insights.sleep_intelligence;
      if (sleepAvail && si && (si.verdict === 'Short / Debt' || si.verdict === 'Restless')) return 'sleep';
      if (sleepAvail && si) return 'sleep';
      if (this.insights.cardio_load && this.insights.cardio_load.zone_mix_30d) return 'cardio';
      if (this.insights.fitness_age) return 'fitness';
      return 'vitals';
    },

    metricHelp(id) {
      return METRIC_HELP[id] || null;
    },

    insightCardHelp(section) {
      return INSIGHT_CARD_HELP[section] || null;
    },

    signalHelpText(key) {
      return SIGNAL_HELP[key] || '';
    },

    toggleSignalHelp(key) {
      this.openSignalHelp = { ...this.openSignalHelp, [key]: !this.openSignalHelp[key] };
    },

    _statusToTone(status) {
      const s = String(status || '').trim().toLowerCase();
      if (s === 'rest' || s === 'red') return 'red';
      if (s === 'take it easy' || s === 'yellow') return 'yellow';
      if (s === 'push') return 'green';
      if (s === 'moderate') return 'blue';
      if (s === 'green') return 'green';
      return 'blue';
    },

    _statusFromBadge(badge) {
      const b = String(badge || '').trim().toLowerCase();
      if (b === 'red') return 'Rest';
      if (b === 'yellow') return 'Take it easy';
      if (b === 'green') return 'Moderate';
      return null;
    },

    normalizeBrief(rawBrief) {
      const b = rawBrief && typeof rawBrief === 'object' ? rawBrief : null;
      const ds = (this.today && this.today.daily_status) || null;
      const liveStatus = ds && ds.status ? ds.status : null;
      const isV2 = Boolean(b && (b.schema_version === 2 || Array.isArray(b.actions) || (typeof b.rationale === 'string' && b.rationale.trim())));
      const briefDate = b && b.created_at ? this._localDateKey(b.created_at) : '';
      const todayKey = (this.today && this.today.date_iso) ? String(this.today.date_iso) : this._localDateKey(new Date().toISOString());
      const isTodayBrief = Boolean(briefDate && briefDate === todayKey);

      let status = liveStatus;
      if (isV2 && b.status && (!liveStatus || isTodayBrief)) {
        status = b.status;
      } else if (!status && b) {
        status = b.status || this._statusFromBadge(b.status_badge) || 'Moderate';
      }
      if (!status) status = 'Moderate';

      const statusTone = this._statusToTone(status);
      const legacyWhatsOff = b ? this.briefBullets(b.whats_off) : [];
      const rationale = b
        ? (isV2 && b.rationale
          ? String(b.rationale).trim()
          : (legacyWhatsOff.length > 0 ? legacyWhatsOff.slice(0, 2).join(' · ') : ''))
        : (ds && Array.isArray(ds.reasons) && ds.reasons.length ? ds.reasons.join(' · ') : '');

      const rawActions = b
        ? (Array.isArray(b.actions) && b.actions.length > 0 ? b.actions : this.briefBullets(b.recommendation))
        : [];
      const actions = rawActions.map((item) => String(item || '').trim()).filter(Boolean).slice(0, 2);

      let drivers = [];
      if (b && Array.isArray(b.insights_drivers) && b.insights_drivers.length > 0) {
        drivers = b.insights_drivers
          .map((d) => {
            if (d && typeof d === 'object') {
              return {
                metric: String(d.metric || 'general').toLowerCase(),
                title: String(d.title || 'Driver').trim(),
                cause: String(d.cause || '').trim(),
                detail: String(d.detail || '').trim(),
              };
            }
            const txt = String(d || '').trim();
            return txt ? { metric: 'general', title: 'Driver', cause: txt, detail: '' } : null;
          })
          .filter(Boolean)
          .slice(0, 3);
      } else if (b && Array.isArray(b.likely_causes) && b.likely_causes.length > 0) {
        drivers = b.likely_causes
          .map((c) => {
            const txt = String(c || '').trim();
            if (!txt) return null;
            const low = txt.toLowerCase();
            let metric = 'general';
            if (low.includes('sleep') || low.includes('rem') || low.includes('bedtime')) metric = 'sleep_debt';
            else if (low.includes('hrv') || low.includes('heart rate') || low.includes('spo2') || low.includes('breath')) metric = 'hrv';
            else if (low.includes('stress')) metric = 'stress';
            else if (low.includes('load') || low.includes('workout') || low.includes('step')) metric = 'acwr';
            return { metric, title: metric === 'sleep_debt' ? 'Sleep pattern' : (metric === 'hrv' ? 'Recovery marker' : (metric === 'stress' ? 'Stress load' : (metric === 'acwr' ? 'Training load' : 'Possible factor'))), cause: txt, detail: '' };
          })
          .filter(Boolean)
          .slice(0, 3);
      }
      if (drivers.length === 0 && ds && Array.isArray(ds.reasons) && ds.reasons.length > 0) {
        drivers = ds.reasons.slice(0, 3).map((r) => {
          const low = String(r || '').toLowerCase();
          let metric = 'general';
          if (low.includes('sleep')) metric = 'sleep_debt';
          else if (low.includes('load') || low.includes('acwr')) metric = 'acwr';
          else if (low.includes('hrv')) metric = 'hrv';
          else if (low.includes('stress')) metric = 'stress';
          else if (low.includes('vital')) metric = 'vitals';
          return { metric, title: metric === 'sleep_debt' ? 'Sleep recovery' : (metric === 'acwr' ? 'Training load' : (metric === 'hrv' ? 'HRV trend' : (metric === 'stress' ? 'Daytime stress' : (metric === 'vitals' ? 'Vitals check' : 'Status driver')))), cause: String(r), detail: '' };
        });
      }

      return {
        isV2,
        hasBrief: Boolean(b),
        status,
        statusTone,
        headline: b && b.headline ? String(b.headline) : 'Daily brief not generated yet',
        rationale,
        actions,
        drivers,
        legacyWhatsOff,
        created_at: b ? b.created_at : null,
        model: b ? b.model : '',
      };
    },

    todayBriefView() {
      return this.normalizeBrief(this.snapshot && this.snapshot.llm_brief ? this.snapshot.llm_brief : null);
    },

    briefBadgeLabel(brief) {
      if (!brief) {
        const ds = this.today && this.today.daily_status;
        return ds && ds.status ? ds.status : 'Moderate';
      }
      if (brief.status) return brief.status;
      if (brief.status_badge === 'green') return 'Good to push';
      if (brief.status_badge === 'yellow') return 'Take it easy';
      if (brief.status_badge === 'red') return 'Rest';
      return brief.status_badge || 'Moderate';
    },

    briefBullets(val) {
      if (Array.isArray(val)) {
        return val.map((item) => String(item || '').trim()).filter(Boolean);
      }
      if (typeof val === 'string' && val.trim()) {
        return [val.trim()];
      }
      return [];
    },

    todayAcwrMicro() {
      const acwr = (this.today && this.today.acwr) || {};
      const ratio = acwr.ratio !== null && acwr.ratio !== undefined ? Number(acwr.ratio) : null;
      if (ratio === null || !Number.isFinite(ratio)) {
        return {
          valueText: '—',
          statusText: 'Building (<14d)',
          markerPct: null,
          color: 'var(--text-muted)',
          subText: acwr.acute_7d !== undefined ? `7d ${Math.round(acwr.acute_7d)}` : 'Need 14d load',
        };
      }
      const clamped = Math.max(0, Math.min(2.0, ratio));
      let color = 'var(--success)';
      let statusText = 'Optimal';
      if (ratio < 0.8) { color = 'var(--primary)'; statusText = 'Low'; }
      else if (ratio > 1.5) { color = 'var(--error)'; statusText = 'High'; }
      else if (ratio > 1.3) { color = 'var(--warning)'; statusText = 'Elevated'; }
      return {
        valueText: `${ratio.toFixed(2)}×`,
        statusText,
        markerPct: (clamped / 2.0) * 100,
        color,
        subText: 'Optimal 0.8–1.3×',
      };
    },

    todayStepsMicro() {
      const rows = (this.snapshot && this.snapshot.series && Array.isArray(this.snapshot.series.last_7d))
        ? this.snapshot.series.last_7d.slice(-7)
        : [];
      const b = (this.snapshot && this.snapshot.baselines) || {};
      const med28 = b.medians_28d && b.medians_28d.steps ? Number(b.medians_28d.steps) : null;
      const avg7 = b.steps_7d_avg !== null && b.steps_7d_avg !== undefined ? Number(b.steps_7d_avg) : null;
      const todayIso = this.today && this.today.date_iso ? String(this.today.date_iso) : '';

      const values = rows.map((r) => (r && r.steps !== null && r.steps !== undefined ? Number(r.steps) : 0));
      const maxVal = Math.max(1000, med28 || 0, ...values);
      const count = Math.max(7, rows.length || 7);
      const bars = [];
      for (let i = 0; i < count; i += 1) {
        const row = rows[i] || null;
        const val = row && row.steps !== null && row.steps !== undefined ? Number(row.steps) : 0;
        const heightPct = val > 0 ? Math.max(6, Math.min(100, (val / maxVal) * 100)) : 4;
        const isToday = Boolean(row && row.date_iso === todayIso);
        const meetsMed = med28 ? val >= med28 : val >= 7000;
        bars.push({
          heightPct: heightPct.toFixed(1),
          fill: isToday ? 'rgba(56,189,248,0.42)' : (meetsMed ? 'var(--c-steps)' : 'rgba(148,163,184,0.55)'),
          dashed: isToday,
        });
      }
      const medBottomPct = med28 !== null && med28 > 0
        ? Math.max(4, Math.min(96, (med28 / maxVal) * 100)).toFixed(1)
        : null;
      return {
        valueText: avg7 !== null && Number.isFinite(avg7) ? `${this.fmtK(avg7)}/d` : '—',
        subText: med28 !== null && med28 > 0 ? `vs ${this.fmtK(med28)} med` : '7d average',
        bars,
        medBottomPct,
      };
    },

    todaySleepMicro() {
      if (!this.isDomainAvailable('sleep')) return null;
      const si = (this.insights && this.insights.sleep_intelligence) || {};
      const debt = si.sleep_debt_7d_min !== null && si.sleep_debt_7d_min !== undefined ? Number(si.sleep_debt_7d_min) : null;
      const score = this.today && this.today.sleep_score !== null && this.today.sleep_score !== undefined
        ? Math.round(Number(this.today.sleep_score))
        : null;
      const absDebt = debt !== null && debt < 0 ? Math.abs(debt) : 0;
      const pct = Math.max(4, Math.min(100, debt !== null ? (debt >= 0 ? 100 : Math.max(8, 100 - (absDebt / 720) * 100)) : 50));
      let color = 'var(--success)';
      let valueText = 'On track';
      if (debt === null) { valueText = '—'; color = 'var(--text-muted)'; }
      else if (debt <= -480) { valueText = `−${this.fmtMinutesHM(absDebt)}`; color = 'var(--error)'; }
      else if (debt <= -180) { valueText = `−${this.fmtMinutesHM(absDebt)}`; color = 'var(--warning)'; }
      else if (debt < 0) { valueText = `−${this.fmtMinutesHM(absDebt)}`; color = 'var(--c-sleep)'; }
      else if (debt > 0) { valueText = `+${this.fmtMinutesHM(debt)}`; color = 'var(--success)'; }
      return {
        valueText,
        scoreText: score !== null ? `Score ${score}` : 'No score',
        scoreColor: this.scoreColor(score),
        barPct: pct,
        color,
      };
    },

    todayStressMicro() {
      const s = this.today && this.today.stress_avg !== null && this.today.stress_avg !== undefined
        ? Math.round(Number(this.today.stress_avg))
        : null;
      const pct = s !== null ? Math.max(4, Math.min(100, s)) : 0;
      const color = s === null ? 'var(--text-muted)' : (s >= 45 ? 'var(--error)' : (s >= 35 ? 'var(--warning)' : 'var(--success)'));
      return {
        valueText: s !== null ? String(s) : '—',
        statusText: s === null ? 'No data' : (s >= 45 ? 'High' : (s >= 35 ? 'Moderate' : 'Low')),
        barPct: pct,
        color,
      };
    },

    briefEvidenceRows() {
      const t = this.today || {};
      const b = (this.snapshot && this.snapshot.baselines) || {};
      const acwr = t.acwr || {};
      const si = (this.insights && this.insights.sleep_intelligence) || {};
      const ds = t.daily_status || {};
      const rows = [];
      if (acwr.acute_7d !== undefined && acwr.chronic_28d_weekly !== undefined) {
        rows.push({
          label: 'Load (7d vs 28d/wk)',
          value: `${Number(acwr.acute_7d).toFixed(1)} vs ${Number(acwr.chronic_28d_weekly).toFixed(1)}`,
        });
      }
      if (b.steps_7d_avg !== null && b.steps_7d_avg !== undefined) {
        const med = b.medians_28d && b.medians_28d.steps ? this.fmtInt(b.medians_28d.steps) : '—';
        rows.push({
          label: 'Steps (7d avg vs 28d med)',
          value: `${this.fmtInt(b.steps_7d_avg)} vs ${med}`,
        });
      }
      if (this.isDomainAvailable('sleep')) {
        const debtTxt = si.sleep_debt_7d_min !== null && si.sleep_debt_7d_min !== undefined
          ? this.fmtSignedMin(si.sleep_debt_7d_min)
          : '—';
        const scoreTxt = t.sleep_score !== null && t.sleep_score !== undefined ? `${Math.round(t.sleep_score)}/100` : '—';
        rows.push({
          label: 'Sleep debt (7d) · Score',
          value: `${debtTxt} · ${scoreTxt}`,
        });
      }
      if (this.isDomainAvailable('hrv') && (t.hrv_last_night !== null && t.hrv_last_night !== undefined)) {
        const delta = b.hrv_delta_pct !== null && b.hrv_delta_pct !== undefined
          ? ` (${b.hrv_delta_pct > 0 ? '+' : '−'}${Math.abs(Math.round(b.hrv_delta_pct))}% vs 28d)`
          : '';
        rows.push({
          label: 'HRV last night',
          value: `${Math.round(t.hrv_last_night)} ms${delta}`,
        });
      }
      if (t.stress_avg !== null && t.stress_avg !== undefined) {
        rows.push({
          label: 'Stress avg',
          value: String(Math.round(t.stress_avg)),
        });
      }
      if (Array.isArray(ds.reasons) && ds.reasons.length > 0) {
        rows.push({
          label: 'Status rule',
          value: ds.reasons.join(' · '),
        });
      }
      return rows;
    },

    insightsDrivers() {
      const latest = this.latestBrief();
      const source = latest && latest.summary ? latest.summary : (this.snapshot && this.snapshot.llm_brief ? this.snapshot.llm_brief : null);
      return this.normalizeBrief(source).drivers;
    },

    insightsDriversAreAi() {
      const latest = this.latestBrief();
      const src = latest || (this.snapshot && this.snapshot.llm_brief ? this.snapshot.llm_brief : null);
      return Boolean(src && src.created_at);
    },

    insightsDriverSourceLabel() {
      const latest = this.latestBrief();
      const src = latest || (this.snapshot && this.snapshot.llm_brief ? this.snapshot.llm_brief : null);
      if (src && src.created_at) return this.formatBriefTime(src.created_at);
      return 'Calculated from recent data';
    },

    insightsSleepDebtTrend() {
      if (!this.isDomainAvailable('sleep')) return null;
      const rows = (this.snapshot && this.snapshot.series && Array.isArray(this.snapshot.series.last_7d))
        ? this.snapshot.series.last_7d.slice(-7)
        : [];
      if (rows.length === 0) return null;
      const deltas = rows.map((r) => {
        if (!r || !r.sleep_seconds) return { label: r ? String(r.date_iso || '').slice(5) : '', deltaMin: null };
        const need = Number(r.sleep_need_min) > 0 ? Number(r.sleep_need_min) : 480;
        return {
          label: String(r.date_iso || '').slice(8),
          deltaMin: Math.round(Number(r.sleep_seconds) / 60 - need),
        };
      });
      const maxAbs = Math.max(60, ...deltas.map((d) => (d.deltaMin !== null ? Math.abs(d.deltaMin) : 0)));
      const bars = deltas.map((d) => {
        if (d.deltaMin === null) return { ...d, hasData: false, heightPct: 0, isPos: true, title: 'No sleep data' };
        return {
          ...d,
          hasData: true,
          heightPct: Math.max(6, Math.min(100, (Math.abs(d.deltaMin) / maxAbs) * 100)),
          isPos: d.deltaMin >= 0,
          title: `${d.label}: ${this.fmtSignedMin(d.deltaMin)} vs need`,
        };
      });
      const si = (this.insights && this.insights.sleep_intelligence) || {};
      const total = si.sleep_debt_7d_min !== null && si.sleep_debt_7d_min !== undefined
        ? this.fmtSignedMin(si.sleep_debt_7d_min)
        : '—';
      const tone = si.sleep_debt_7d_min !== null && si.sleep_debt_7d_min <= -240
        ? 'var(--warning)'
        : (si.sleep_debt_7d_min !== null && si.sleep_debt_7d_min < 0 ? 'var(--c-sleep)' : 'var(--success)');
      return { bars, totalText: total, tone };
    },

    insightsSleepStressPattern() {
      const rows = (this.snapshot && this.snapshot.series && Array.isArray(this.snapshot.series.last_7d))
        ? this.snapshot.series.last_7d
        : [];
      const items = [];
      if (this.isDomainAvailable('sleep')) {
        const remVals = [];
        const deepVals = [];
        for (const r of rows) {
          const total = r && r.sleep_seconds ? Number(r.sleep_seconds) : 0;
          if (total <= 0) continue;
          if (r.rem_sleep_seconds !== null && r.rem_sleep_seconds !== undefined) remVals.push((Number(r.rem_sleep_seconds) / total) * 100);
          if (r.deep_sleep_seconds !== null && r.deep_sleep_seconds !== undefined) deepVals.push((Number(r.deep_sleep_seconds) / total) * 100);
        }
        const avgRem = remVals.length ? Math.round(remVals.reduce((a, b) => a + b, 0) / remVals.length) : null;
        const avgDeep = deepVals.length ? Math.round(deepVals.reduce((a, b) => a + b, 0) / deepVals.length) : null;
        if (avgRem !== null) {
          items.push({
            label: 'REM (7d avg)',
            valueText: `${avgRem}%`,
            normText: 'Norm 20–25%',
            pct: Math.min(100, (avgRem / 35) * 100),
            normLeftPct: (20 / 35) * 100,
            normWidthPct: (5 / 35) * 100,
            color: avgRem < 18 ? 'var(--warning)' : 'var(--c-sleep)',
            target: 'sleep',
          });
        }
        if (avgDeep !== null) {
          items.push({
            label: 'Deep (7d avg)',
            valueText: `${avgDeep}%`,
            normText: 'Norm 15–20%',
            pct: Math.min(100, (avgDeep / 35) * 100),
            normLeftPct: (15 / 35) * 100,
            normWidthPct: (5 / 35) * 100,
            color: avgDeep < 13 ? 'var(--warning)' : 'var(--primary)',
            target: 'sleep',
          });
        }
      }
      const sb = this.insights && this.insights.cardio_load && this.insights.cardio_load.stress_balance_7d;
      const highPct = sb && sb.high_pct !== null && sb.high_pct !== undefined ? Math.round(Number(sb.high_pct)) : null;
      if (highPct !== null) {
        items.push({
          label: 'High stress (7d)',
          valueText: `${highPct}%`,
          normText: 'Aim <20%',
          pct: Math.min(100, (highPct / 40) * 100),
          normLeftPct: 0,
          normWidthPct: (20 / 40) * 100,
          color: highPct >= 25 ? 'var(--warning)' : 'var(--success)',
          target: 'vitals',
        });
      }
      return items.length > 0 ? items : null;
    },

    insightsLoadTrajectory() {
      const rows = (this.snapshot && this.snapshot.series && Array.isArray(this.snapshot.series.last_30d))
        ? this.snapshot.series.last_30d
        : [];
      const atlSeries = rows.map((r) => (r && r.atl !== null && r.atl !== undefined ? Number(r.atl) : null));
      const ctlSeries = rows.map((r) => (r && r.ctl !== null && r.ctl !== undefined ? Number(r.ctl) : null));
      const valid = [...atlSeries, ...ctlSeries].filter((v) => v !== null && Number.isFinite(v));
      if (valid.length < 3) return null;
      const maxVal = Math.max(10, ...valid);
      const minVal = 0;
      const w = 180;
      const h = 48;
      const pad = 3;
      const toPoints = (arr) => {
        const pts = [];
        for (let i = 0; i < arr.length; i += 1) {
          const v = arr[i];
          if (v === null || !Number.isFinite(v)) continue;
          const x = arr.length === 1 ? w / 2 : (i / (arr.length - 1)) * w;
          const y = h - pad - ((v - minVal) / (maxVal - minVal)) * (h - pad * 2);
          pts.push(`${x.toFixed(1)},${y.toFixed(1)}`);
        }
        return pts.join(' ');
      };
      const lastAtl = [...atlSeries].reverse().find((v) => v !== null && Number.isFinite(v));
      const lastCtl = [...ctlSeries].reverse().find((v) => v !== null && Number.isFinite(v));
      return {
        atlPoints: toPoints(atlSeries),
        ctlPoints: toPoints(ctlSeries),
        atlText: lastAtl !== undefined ? lastAtl.toFixed(0) : '—',
        ctlText: lastCtl !== undefined ? lastCtl.toFixed(0) : '—',
        ratioText: this.today && this.today.acwr && this.today.acwr.ratio !== null && this.today.acwr.ratio !== undefined
          ? `${Number(this.today.acwr.ratio).toFixed(2)}× ratio`
          : 'Building',
      };
    },

    briefHistoryDetails(b) {
      const s = (b && b.summary) || {};
      const actions = Array.isArray(s.actions) && s.actions.length > 0 ? s.actions : this.briefBullets(s.recommendation);
      return {
        rationale: typeof s.rationale === 'string' ? s.rationale.trim() : '',
        actions,
        watchOuts: Array.isArray(s.watch_outs) ? s.watch_outs : [],
      };
    },

    formatBriefTime(iso) {
      if (!iso) return 'Not configured yet';
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return `Brief · ${String(iso).slice(0, 16)}`;
      const pad = (n) => String(n).padStart(2, '0');
      const hhmm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
      const now = new Date();
      const sameDay = d.getFullYear() === now.getFullYear()
        && d.getMonth() === now.getMonth()
        && d.getDate() === now.getDate();
      if (sameDay) {
        return `${d.getHours() < 12 ? 'Morning brief' : 'Brief'} · ${hhmm}`;
      }
      return `Brief · ${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hhmm}`;
    },

    signalStatusStyle(hs) {
      const st = hs ? hs.status : 'ok';
      if (st === 'no_data') return 'background:rgba(148,163,184,0.16);color:var(--text-muted);';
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
      if (h > 0 && m > 0) return `${sign}${h}h ${m}m`;
      if (h > 0) return `${sign}${h}h`;
      return `${sign}${m}m`;
    },

    fmtMinutesHM(val) {
      if (val === null || val === undefined || Number.isNaN(Number(val))) return '—';
      const total = Math.round(Number(val));
      const abs = Math.abs(total);
      const h = Math.floor(abs / 60);
      const m = abs % 60;
      if (h > 0 && m > 0) return `${h}h ${m}m`;
      if (h > 0) return `${h}h`;
      return `${m}m`;
    },

    fmtSleepBalanceMain() {
      const si = this.insights.sleep_intelligence;
      if (!si || si.sleep_debt_7d_min === null || si.sleep_debt_7d_min === undefined) return '—';
      const val = Math.round(Number(si.sleep_debt_7d_min));
      if (val < 0) return `${this.fmtMinutesHM(Math.abs(val))} short`;
      if (val === 0) return 'On track';
      return `+${this.fmtMinutesHM(val)} ahead`;
    },

    fmtSleepBalanceSub() {
      const si = this.insights.sleep_intelligence;
      if (!si || si.sleep_debt_7d_min === null || si.sleep_debt_7d_min === undefined) return '';
      const val = Number(si.sleep_debt_7d_min);
      if (val <= -120) {
        const nights = Math.abs(val) / 480;
        return `~${nights.toFixed(1)} nights behind over 7d`;
      }
      if (val < 0) return 'Slightly under target over 7d';
      return 'Meeting weekly Sleep Need';
    },

    sleepEfficiencyTag() {
      const eff = this.insights.sleep_intelligence && this.insights.sleep_intelligence.sleep_efficiency_pct;
      if (eff === null || eff === undefined) return '—';
      const tag = eff >= 85 ? 'Good' : (eff >= 80 ? 'Fair' : 'Low');
      return `${Math.round(eff)}% (${tag})`;
    },

    weekendShiftLabel() {
      const mins = this.insights.sleep_intelligence && this.insights.sleep_intelligence.social_jetlag_min;
      if (mins === null || mins === undefined) return '—';
      const tag = mins <= 30 ? 'Steady' : (mins <= 60 ? 'Mild' : 'Shifted');
      return `${this.fmtMinutesHM(mins)} (${tag})`;
    },

    sleepIntelNote() {
      const si = this.insights.sleep_intelligence;
      if (!si) return '';
      const parts = [];
      if (si.sleep_avg_hr) parts.push(`Avg sleep HR ${Math.round(si.sleep_avg_hr)} bpm`);
      if (si.sleep_avg_stress !== null && si.sleep_avg_stress !== undefined) parts.push(`Stress ${Math.round(si.sleep_avg_stress)}`);
      if (si.awake_count !== null && si.awake_count !== undefined) {
        parts.push(`${si.awake_count} brief ${si.awake_count === 1 ? 'awakening' : 'awakenings'}`);
      }
      if (si.nap_min > 0) parts.push(`Nap ${this.fmtMinutesHM(si.nap_min)}`);
      return parts.length ? parts.join(' · ') : 'Compares last 7 nights against your personal Sleep Need.';
    },

    signalDisplayTitle(sig) {
      if (!sig) return '';
      const map = {
        resting_hr: 'Resting Heart Rate',
        hrv: 'Recovery (HRV)',
        respiration: 'Breathing Rate',
        spo2_breathing: 'Overnight Oxygen (SpO2)',
        sleep_stress: 'Overnight Stress',
        hr_dip: 'Sleep HR Dip (vs day)',
      };
      return map[sig.key] || sig.label || sig.key;
    },

    signalBaselinePrefix(sig) {
      return sig && sig.baseline_kind === 'avg' ? '28d avg: ' : 'Normal: ';
    },

    signalBadgeLabel(sig) {
      if (!sig || sig.status === 'no_data') return 'No data';
      if (sig.status !== 'flagged') return 'Normal';
      if (sig.key === 'hrv') return 'Below normal';
      if (sig.key === 'hr_dip') return 'Shallow drop';
      if (sig.key === 'spo2_breathing') return this.isSevereSignal(sig) ? 'Low oxygen' : 'Brief dip';
      return 'Elevated';
    },

    isSevereSignal(sig) {
      if (!sig || sig.status !== 'flagged') return false;
      if (sig.key !== 'spo2_breathing') return false;
      if (typeof sig.severe === 'boolean') return sig.severe;
      const isLowAvg = sig.avg_value !== null && sig.avg_value !== undefined && Number(sig.avg_value) < 94;
      const isDeepDip = sig.numeric_value !== null && sig.numeric_value !== undefined && Number(sig.numeric_value) < 85;
      const isDisruption = typeof sig.note === 'string' && sig.note.startsWith('Breathing disruption:');
      return isLowAvg || isDeepDip || isDisruption;
    },

    signalBadgeStyle(sig) {
      if (!sig || sig.status === 'no_data') return 'background:rgba(148,163,184,0.16);color:var(--text-muted);';
      if (sig.status !== 'flagged') return 'background:rgba(45,212,143,0.16);color:var(--success);';
      if (this.isSevereSignal(sig)) return 'background:rgba(244,91,105,0.16);color:var(--error);';
      return 'background:rgba(245,185,66,0.16);color:var(--warning);';
    },

    fitnessAgeGap() {
      const fa = this.insights.fitness_age;
      if (!fa || fa.chronological_age === null || fa.chronological_age === undefined) return '—';
      const diff = fa.fitness_age - fa.chronological_age;
      if (Math.abs(diff) < 0.1) return 'Matches age';
      const abs = Math.abs(diff).toFixed(1);
      return diff < 0 ? `${abs} yr younger` : `${abs} yr older`;
    },

    fitnessAgeScale() {
      const fa = this.insights && this.insights.fitness_age;
      if (!fa || fa.fitness_age === null || fa.fitness_age === undefined) return null;
      const real = fa.chronological_age !== null && fa.chronological_age !== undefined ? Number(fa.chronological_age) : null;
      const cur = Number(fa.fitness_age);
      const ach = fa.achievable_fitness_age !== null && fa.achievable_fitness_age !== undefined ? Number(fa.achievable_fitness_age) : null;
      if (real === null || ach === null || real <= ach) return null;
      const span = real - ach;
      const markerPct = Math.max(0, Math.min(100, ((real - cur) / span) * 100));
      const diff = cur - real;
      const deltaLabel = Math.abs(diff) < 0.1
        ? 'Matches age'
        : `${diff < 0 ? '−' : '+'}${Math.abs(diff).toFixed(1)} yr`;
      const potLeft = Math.max(0, cur - ach);
      return {
        realAge: real.toFixed(0),
        currentAge: cur.toFixed(1),
        achievableAge: ach.toFixed(1),
        markerPct: Math.round(markerPct),
        deltaLabel,
        deltaColor: diff <= -0.1 ? 'var(--success)' : (diff >= 0.1 ? 'var(--warning)' : 'var(--text-muted)'),
        potentialLeft: potLeft >= 0.1 ? `${potLeft.toFixed(1)} yrs potential left` : 'At best possible',
      };
    },

    fitnessAgeCards() {
      const fa = this.insights && this.insights.fitness_age;
      if (!fa || !Array.isArray(fa.levers)) return { cards: [], onTarget: [] };
      const curAge = fa.fitness_age !== null && fa.fitness_age !== undefined ? Number(fa.fitness_age) : null;
      const byKey = new Map(fa.levers.map((lv) => [lv.key, lv]));
      const usedKeys = new Set();
      const cards = [];

      const gainLabel = (potAge) => {
        if (curAge === null || potAge === null || potAge === undefined) return '';
        const diff = curAge - Number(potAge);
        return diff > 0.05 ? `−${diff.toFixed(1)} yrs` : '';
      };

      const bodyFat = byKey.get('bodyFat') || byKey.get('bodyFatPct');
      const bmi = byKey.get('bmi');
      if (bodyFat && bodyFat.target_value !== null && bodyFat.target_value !== undefined) {
        usedKeys.add(bodyFat.key);
        if (bmi) usedKeys.add('bmi');
        const curBf = bodyFat.value !== null && bodyFat.value !== undefined ? Number(bodyFat.value) : null;
        const tgtBf = Number(bodyFat.target_value);
        const rangeMin = 8;
        const rangeMax = Math.max(35, curBf !== null ? Math.ceil(curBf + 4) : 35);
        const rangeSpan = Math.max(1, rangeMax - rangeMin);
        const currentPct = curBf !== null
          ? Math.max(0, Math.min(100, Math.round(((curBf - rangeMin) / rangeSpan) * 100)))
          : 0;
        const targetPct = Math.max(0, Math.min(100, Math.round(((tgtBf - rangeMin) / rangeSpan) * 100)));
        const curWeight = this.today && this.today.weight && this.today.weight.value
          ? Number(this.today.weight.value)
          : null;
        let sub = 'Based on logged body fat %';
        if (curWeight && curBf !== null && curBf < 90 && tgtBf < 90) {
          const ffm = curWeight * (1 - curBf / 100);
          const targetKg = Math.round((ffm / (1 - tgtBf / 100)) * 10) / 10;
          sub = `${curWeight.toFixed(1)} → ${targetKg.toFixed(1)} kg (keeping lean mass)`;
        }
        cards.push({
          key: 'body_fat',
          title: 'Body composition (Body Fat %)',
          badge: gainLabel(bodyFat.potential_age),
          sub,
          note: 'Based on logged body fat % (keeps current fat-free mass).',
          bars: [
            {
              kind: 'range',
              label: 'Body Fat %',
              text: `${curBf !== null ? curBf.toFixed(1) + '%' : '—'} → ${tgtBf.toFixed(1)}%`,
              unit: '%',
              rangeMin,
              rangeMax,
              currentPct,
              targetPct,
            },
          ],
        });
      } else if (bmi && bmi.target_value !== null && bmi.target_value !== undefined) {
        usedKeys.add('bmi');
        const curBmi = bmi.value !== null && bmi.value !== undefined ? Number(bmi.value) : null;
        const tgtBmi = Number(bmi.target_value);
        const rangeMin = 18;
        const rangeMax = Math.max(30, curBmi !== null ? Math.ceil(curBmi + 2) : 30);
        const rangeSpan = Math.max(1, rangeMax - rangeMin);
        const currentPct = curBmi !== null
          ? Math.max(0, Math.min(100, Math.round(((curBmi - rangeMin) / rangeSpan) * 100)))
          : 0;
        const targetPct = Math.max(0, Math.min(100, Math.round(((tgtBmi - rangeMin) / rangeSpan) * 100)));
        const curWeight = this.today && this.today.weight && this.today.weight.value
          ? Number(this.today.weight.value)
          : null;
        const profile = this.insights && this.insights.user_profile;
        const heightCm = profile && profile.height_cm ? Number(profile.height_cm) : null;
        const targetKg = heightCm && heightCm > 0
          ? Math.round(tgtBmi * Math.pow(heightCm / 100, 2) * 10) / 10
          : (curWeight && curBmi && curBmi > 0
              ? Math.round(curWeight * (tgtBmi / curBmi) * 10) / 10
              : null);
        let sub = 'Garmin BMI model';
        if (curWeight && targetKg) {
          sub = `${curWeight.toFixed(1)} → ${targetKg.toFixed(1)} kg (Garmin BMI model)`;
        } else if (targetKg) {
          sub = `Target ~${targetKg.toFixed(1)} kg (Garmin BMI model)`;
        }
        cards.push({
          key: 'bmi',
          title: 'Body composition (BMI)',
          badge: gainLabel(bmi.potential_age),
          sub,
          note: 'BMI ignores muscle mass; Garmin uses body fat % if logged.',
          bars: [
            {
              kind: 'range',
              label: 'BMI',
              text: `${curBmi !== null ? curBmi.toFixed(1) : '—'} → ${tgtBmi.toFixed(1)}`,
              unit: '',
              rangeMin,
              rangeMax,
              currentPct,
              targetPct,
            },
          ],
        });
      }

      const vigMin = byKey.get('vigorousMinutesAvg');
      const vigDays = byKey.get('vigorousDaysAvg');
      const hasVigMin = Boolean(vigMin && vigMin.target_value !== null && vigMin.target_value !== undefined);
      const hasVigDays = Boolean(vigDays && vigDays.target_value !== null && vigDays.target_value !== undefined);
      if (hasVigMin || hasVigDays) {
        const bars = [];
        let bestPot = null;
        let numWeeks = null;
        if (hasVigMin) {
          usedKeys.add('vigorousMinutesAvg');
          const v = Number(vigMin.value || 0);
          const t = Number(vigMin.target_value || 1);
          bars.push({
            label: 'Minutes / wk',
            text: `${Math.round(v)} / ${Math.round(t)} min`,
            pct: Math.max(0, Math.min(100, Math.round((v / t) * 100))),
          });
          if (vigMin.potential_age !== null && vigMin.potential_age !== undefined) {
            bestPot = bestPot === null ? Number(vigMin.potential_age) : Math.min(bestPot, Number(vigMin.potential_age));
          }
          if (vigMin.num_weeks) numWeeks = vigMin.num_weeks;
        }
        if (hasVigDays) {
          usedKeys.add('vigorousDaysAvg');
          const v = Number(vigDays.value || 0);
          const t = Number(vigDays.target_value || 1);
          const vTxt = Number.isInteger(v) ? String(v) : v.toFixed(1);
          const tTxt = Number.isInteger(t) ? String(t) : t.toFixed(1);
          bars.push({
            label: 'Days / wk',
            text: `${vTxt} / ${tTxt} days`,
            pct: Math.max(0, Math.min(100, Math.round((v / t) * 100))),
          });
          if (vigDays.potential_age !== null && vigDays.potential_age !== undefined) {
            bestPot = bestPot === null ? Number(vigDays.potential_age) : Math.min(bestPot, Number(vigDays.potential_age));
          }
          if (!numWeeks && vigDays.num_weeks) numWeeks = vigDays.num_weeks;
        }
        cards.push({
          key: 'vigorous',
          title: 'Vigorous activity',
          badge: gainLabel(bestPot),
          sub: numWeeks ? `${numWeeks}w avg` : 'Recent avg',
          bars,
        });
      }

      const onTarget = [];
      for (const lv of fa.levers) {
        if (usedKeys.has(lv.key)) continue;
        if (lv.target_value === null || lv.target_value === undefined) {
          const valSuffix = lv.value !== null && lv.value !== undefined
            ? (lv.key === 'rhr' ? ` (${Math.round(lv.value)} bpm)` : ` (${lv.value})`)
            : '';
          onTarget.push(`${lv.label} ✓${valSuffix}`);
        } else {
          const v = lv.value !== null && lv.value !== undefined ? Number(lv.value) : 0;
          const t = Number(lv.target_value || 1);
          cards.push({
            key: lv.key,
            title: lv.label,
            badge: gainLabel(lv.potential_age),
            sub: '',
            bars: [
              {
                label: lv.label,
                text: `${lv.value ?? '—'} → ${lv.target_value}`,
                pct: t > 0 ? Math.max(0, Math.min(100, Math.round((v / t) * 100))) : 0,
              },
            ],
          });
        }
      }
      return { cards, onTarget };
    },

    cardioBalanceHint() {
      const zm = this.insights.cardio_load && this.insights.cardio_load.zone_mix_30d;
      if (!zm) return '';
      if (zm.easy_pct >= 88) return 'Mostly easy — room for 1 harder session/week';
      if (zm.easy_pct >= 72) return 'Well balanced (close to 80/20 sweet spot)';
      return 'Intensity-heavy — add more easy recovery time';
    },

    latestBrief() {
      return this.briefs.length > 0 ? this.briefs[0] : null;
    },

    _localDateKey(iso) {
      if (!iso) return '';
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return String(iso).slice(0, 10);
      const pad = (n) => String(n).padStart(2, '0');
      return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
    },

    dailyBriefMetricsText(dateKey) {
      const rows = (this.snapshot && this.snapshot.series && Array.isArray(this.snapshot.series.last_30d))
        ? this.snapshot.series.last_30d
        : [];
      const row = rows.find((r) => r && r.date_iso === dateKey);
      if (!row) return '';
      const parts = [];
      if (row.sleep_seconds) parts.push(this.fmtDuration(row.sleep_seconds));
      if (row.hrv_last_night !== null && row.hrv_last_night !== undefined) {
        parts.push(`HRV ${Math.round(row.hrv_last_night)}`);
      }
      if (row.resting_hr !== null && row.resting_hr !== undefined && parts.length < 2) {
        parts.push(`RHR ${Math.round(row.resting_hr)}`);
      }
      return parts.join(' · ');
    },

    dailyBriefHistory() {
      const latest = this.latestBrief();
      const latestDay = latest ? this._localDateKey(latest.created_at) : '';
      const seenDays = new Set();
      const out = [];
      for (const b of this.briefs) {
        const dayKey = this._localDateKey(b.created_at);
        if (!dayKey || dayKey === latestDay || seenDays.has(dayKey)) continue;
        seenDays.add(dayKey);
        out.push({
          ...b,
          dayKey,
          shortDate: this.formatShortDate(b.created_at),
          dayMetrics: this.dailyBriefMetricsText(dayKey),
        });
      }
      return out;
    },

    fmtBriefMeta(b) {
      if (!b) return '';
      if (b.created_at) return this.formatBriefTime(b.created_at);
      return 'AI summary';
    },

    fmtBriefDiagnostics(b) {
      if (!b) return '';
      const parts = [];
      if (b.model) parts.push(`Model: ${b.model}`);
      if (b.input_tokens !== null && b.input_tokens !== undefined) {
        parts.push(`Tokens: ${b.input_tokens}/${b.output_tokens ?? '—'}`);
      }
      if (b.cost_usd !== null && b.cost_usd !== undefined) {
        parts.push(`Cost: $${Number(b.cost_usd).toFixed(4)}`);
      }
      if (b.latency_ms !== null && b.latency_ms !== undefined) {
        parts.push(`Latency: ${b.latency_ms}ms`);
      }
      return parts.join(' · ');
    },

    cardioTotalLabel() {
      const zm = this.insights.cardio_load && this.insights.cardio_load.zone_mix_30d;
      if (!zm) return 'No zone data in 30d';
      return `Workout HR zones · 30d · ${this.fmtMinutesHM(zm.total_min)}`;
    },

    cardioWeeklyAvgLabel() {
      const zm = this.insights.cardio_load && this.insights.cardio_load.zone_mix_30d;
      if (!zm || !zm.total_min) return '—';
      const weeklyMin = Math.round(Number(zm.total_min) / (30 / 7));
      return `~${this.fmtMinutesHM(weeklyMin)} / wk`;
    },

    weeklyIntensityLabel() {
      const wi = this.insights.cardio_load && this.insights.cardio_load.weekly_intensity;
      if (!wi || wi.minutes === null || wi.minutes === undefined) return '—';
      return `${this.fmtMinutesHM(wi.minutes)} / ${this.fmtMinutesHM(wi.goal_min)}`;
    },

    cardioEasyHardBreakdown() {
      const zm = this.insights.cardio_load && this.insights.cardio_load.zone_mix_30d;
      if (!zm) return null;
      const total = Number(zm.total_min || 0);
      const easyPct = Math.round(Number(zm.easy_pct || 0));
      const hardPct = 100 - easyPct;
      const easyMin = Math.round(total * (easyPct / 100));
      const hardMin = Math.max(0, total - easyMin);
      return {
        easyPct,
        hardPct,
        easyHM: this.fmtMinutesHM(easyMin),
        hardHM: this.fmtMinutesHM(hardMin),
        totalHM: this.fmtMinutesHM(total),
        verdict: this.cardioBalanceHint(),
      };
    },

    insightTiles() {
      const hs = this.insights.health_signals;
      const si = this.insights.sleep_intelligence;
      const fa = this.insights.fitness_age;
      const cl = this.insights.cardio_load;
      const zm = cl && cl.zone_mix_30d;
      const ce = cl && cl.cardio_efficiency;

      const shortName = {
        resting_hr: 'RHR',
        hrv: 'HRV',
        respiration: 'Breathing',
        spo2_breathing: 'SpO2',
        sleep_stress: 'Stress',
        hr_dip: 'HR Dip',
      };
      const flaggedSignals = hs && Array.isArray(hs.signals)
        ? hs.signals.filter((s) => s.status === 'flagged')
        : [];
      const flaggedNames = flaggedSignals.map((s) => shortName[s.key] || s.label);
      const totalSignals = (hs && hs.total_count) || (hs && Array.isArray(hs.signals) ? hs.signals.length : 6);
      const availableSignals = hs && hs.available_count !== undefined
        ? hs.available_count
        : (hs && Array.isArray(hs.signals) ? hs.signals.filter((s) => s.status !== 'no_data').length : totalSignals);
      const anomalyCount = hs ? hs.anomaly_count : 0;
      let vitalsVal = 'Normal';
      let vitalsSub = `${availableSignals}/${totalSignals} normal`;
      let vitalsTone = 'var(--success)';
      let vitalsDot = 'var(--success)';
      if (!hs || hs.status === 'no_data' || availableSignals === 0) {
        vitalsVal = 'No data';
        vitalsSub = `0/${totalSignals} tracked`;
        vitalsTone = 'var(--text-muted)';
        vitalsDot = '';
      } else {
        if (anomalyCount >= 3) {
          vitalsVal = 'Check';
        } else if (anomalyCount === 2 || (anomalyCount >= 1 && availableSignals <= 2)) {
          vitalsVal = 'Watch';
        } else if (anomalyCount === 1) {
          vitalsVal = '1 flag';
        } else {
          vitalsVal = 'Normal';
        }
        if (flaggedSignals.length === 1) {
          const fs = flaggedSignals[0];
          const label = shortName[fs.key] || fs.label;
          vitalsSub = fs.value && fs.value !== '—' ? `${label} ${fs.value}` : label;
        } else if (flaggedNames.length > 1) {
          vitalsSub = flaggedNames.length <= 3
            ? flaggedNames.join(' · ')
            : `${flaggedNames.slice(0, 2).join(' · ')} +${flaggedNames.length - 2}`;
        }
        vitalsTone = (hs.status === 'alert' || anomalyCount >= 3)
          ? 'var(--error)'
          : (anomalyCount >= 1 ? 'var(--warning)' : 'var(--success)');
        vitalsDot = vitalsTone;
      }

      const sleepSec = this.today && this.today.sleep_seconds;
      const sleepVal = sleepSec ? this.fmtDuration(sleepSec) : (si ? si.verdict : '—');
      let sleepSub = '—';
      if (si && si.sleep_debt_7d_min !== null && si.sleep_debt_7d_min !== undefined) {
        const dMin = Math.round(Number(si.sleep_debt_7d_min));
        if (dMin < 0) {
          sleepSub = `${this.fmtMinutesHM(Math.abs(dMin))} debt (7d)`;
        } else if (dMin === 0) {
          sleepSub = '7d: On track';
        } else {
          sleepSub = `7d: +${this.fmtMinutesHM(dMin)} ahead`;
        }
      } else if (si && si.next_sleep_need_min) {
        sleepSub = `Need ${this.fmtMinutesHM(si.next_sleep_need_min)}`;
      }
      const sleepFlagged = Boolean(si && (si.verdict === 'Short / Debt' || si.verdict === 'Restless'));
      const sleepTone = sleepFlagged
        ? 'var(--warning)'
        : (si && si.verdict === 'Restorative' ? 'var(--success)' : 'var(--text-muted)');

      const faVal = fa && fa.fitness_age !== null ? `${fa.fitness_age.toFixed(1)} yrs` : '—';
      const faSubParts = [];
      if (fa && fa.chronological_age !== null && fa.chronological_age !== undefined) {
        faSubParts.push(this.fitnessAgeGap());
      }
      if (fa && fa.achievable_fitness_age !== null && fa.achievable_fitness_age !== undefined) {
        faSubParts.push(`Achievable ${fa.achievable_fitness_age.toFixed(1)}`);
      }
      const faSub = faSubParts.length ? faSubParts.join(' · ') : '—';

      const cardioVal = zm ? `${Math.round(zm.easy_pct)}% easy` : '—';
      const cardioSub = ce && ce.delta_pct !== null && ce.delta_pct !== undefined
        ? `${ce.delta_pct > 0 ? '+' : ''}${ce.delta_pct}% pace-HR · 30d`
        : (zm ? `${this.fmtMinutesHM(zm.total_min)} · 30d` : '30d zones');
      const cardioTone = ce && ce.delta_pct !== null && ce.delta_pct >= 0 ? 'var(--success)' : 'var(--text-muted)';

      const tiles = [
        {
          id: 'vitals',
          label: 'Vitals',
          value: vitalsVal,
          sub: vitalsSub,
          tone: vitalsTone,
          dotColor: vitalsDot,
        },
        {
          id: 'sleep',
          label: 'Sleep · last night',
          value: sleepVal,
          sub: sleepSub,
          tone: sleepTone,
          dotColor: sleepFlagged ? 'var(--warning)' : (si && si.verdict === 'Restorative' ? 'var(--success)' : ''),
        },
        {
          id: 'fitness',
          label: 'Fitness Age',
          value: faVal,
          sub: faSub,
          tone: 'var(--text-muted)',
          dotColor: '',
        },
        {
          id: 'cardio',
          label: 'Cardio Mix',
          value: cardioVal,
          sub: cardioSub,
          tone: cardioTone,
          dotColor: '',
        },
      ];
      return this.isDomainAvailable('sleep')
        ? tiles
        : tiles.filter((item) => item.id !== 'sleep');
    },

    visibleVitals() {
      const hs = this.insights.health_signals;
      if (!hs || !Array.isArray(hs.signals)) return [];
      const rank = { flagged: 0, ok: 1 };
      return hs.signals
        .filter((s) => s.status !== 'no_data')
        .sort((a, b) => (rank[a.status] ?? 9) - (rank[b.status] ?? 9));
    },

    hiddenVitalsSummary() {
      const hs = this.insights.health_signals;
      if (!hs || !Array.isArray(hs.signals)) return '';
      const hidden = hs.signals.filter((s) => s.status === 'no_data');
      if (!hidden.length) return '';
      return `Hidden (no reading in last 3d): ${hidden.map((s) => this.signalDisplayTitle(s)).join(', ')}`;
    },

    signalStaleDateLabel(sig) {
      if (!sig || !sig.is_stale || !sig.as_of_date) return '';
      return `As of ${this.formatShortDate(sig.as_of_date)}`;
    },

    aerobicTrendLabel() {
      const ce = this.insights.cardio_load && this.insights.cardio_load.cardio_efficiency;
      if (!ce) return '—';
      if (ce.delta_pct === null || ce.delta_pct === undefined) return 'Building baseline';
      if (ce.delta_pct >= 1.0) return `+${ce.delta_pct}% improving`;
      if (ce.delta_pct <= -1.0) return `${ce.delta_pct}% dipping`;
      return `${ce.delta_pct > 0 ? '+' : ''}${ce.delta_pct}% steady`;
    },

    highStressLabel() {
      const sb = this.insights.cardio_load && this.insights.cardio_load.stress_balance_7d;
      if (!sb || sb.high_pct === null || sb.high_pct === undefined) return '—';
      return `${Math.round(sb.high_pct)}% of day`;
    },

    restStressSubline() {
      const sb = this.insights.cardio_load && this.insights.cardio_load.stress_balance_7d;
      if (!sb || sb.rest_pct === null || sb.rest_pct === undefined) return '';
      return `Rest: ${Math.round(sb.rest_pct)}% of day`;
    },

    briefBadgeStyle(brief) {
      const tone = brief && brief.status
        ? this._statusToTone(brief.status)
        : (brief && brief.status_badge ? this._statusToTone(brief.status_badge) : this._statusToTone(this.today && this.today.daily_status ? this.today.daily_status.status : ''));
      if (tone === 'green') return 'background:rgba(45,212,143,0.16);color:var(--success);';
      if (tone === 'yellow') return 'background:rgba(245,185,66,0.16);color:var(--warning);';
      if (tone === 'red') return 'background:rgba(244,91,105,0.16);color:var(--error);';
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
      const cleaned = String(raw).trim().replace(/_v\d+$/i, '');
      return (cleaned || String(raw).trim()).replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
    },

    formatDate(iso) {
      if (!iso) return '';
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) {
        return String(iso).slice(0, 16).replace('T', ' ');
      }
      const pad = (n) => String(n).padStart(2, '0');
      return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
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

  };
}
