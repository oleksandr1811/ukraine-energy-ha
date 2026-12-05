/*
 * Ukraine Energy card — power outage timeline for Home Assistant dashboards.
 * Served and loaded automatically by the Ukraine Energy integration.
 * Schedules: Telegram bot "Tviy Elektryk" (@tviy_elektrik_bot).
 * No dependencies; plain Web Component.
 */
(() => {
  const CARD_TYPE = "ukraine-energy-card";
  const VERSION = "1.0.0";
  const KYIV = "Europe/Kyiv";
  const DAY_MIN = 1440;

  const I18N = {
    en: {
      power_on: "Power on",
      outage: "No power",
      possible_outage: "Possible outage",
      emergency: "Emergency outages",
      unknown: "No schedule yet",
      unavailable: "Unavailable",
      today: "Today",
      tomorrow: "Tomorrow",
      next_outage: "Next outage at {time}",
      next_outage_tomorrow: "Next outage tomorrow at {time}",
      power_back: "Power back at {time}",
      power_back_tomorrow: "Power back tomorrow at {time}",
      in: "in {d}",
      until: "until {time}",
      until_tomorrow: "until tomorrow {time}",
      no_outages_today: "No outages planned today",
      no_outages_known: "No outages planned",
      emergency_hint: "The schedule may not apply",
      waiting: "Waiting for data from the bot",
      no_outages: "No outages",
      not_published: "Not published yet",
      possible: "possible",
      updated: "Updated {time}",
      hours: "h",
      minutes: "min",
      legend_on: "Power",
      legend_off: "Outage",
      legend_maybe: "Possible",
      pick_entity: "Choose the “Electricity” sensor of a Ukraine Energy queue",
      entity: "Electricity sensor",
      title: "Title (optional)",
      show_tomorrow: "Show tomorrow",
      show_intervals: "Show outage times",
    },
    uk: {
      power_on: "Світло є",
      outage: "Світла немає",
      possible_outage: "Можливе відключення",
      emergency: "Екстрені відключення",
      unknown: "Графіка ще немає",
      unavailable: "Недоступно",
      today: "Сьогодні",
      tomorrow: "Завтра",
      next_outage: "Наступне відключення о {time}",
      next_outage_tomorrow: "Наступне відключення завтра о {time}",
      power_back: "Світло з'явиться о {time}",
      power_back_tomorrow: "Світло з'явиться завтра о {time}",
      in: "через {d}",
      until: "до {time}",
      until_tomorrow: "до завтра {time}",
      no_outages_today: "Сьогодні відключень не заплановано",
      no_outages_known: "Відключень не заплановано",
      emergency_hint: "Графік може не діяти",
      waiting: "Чекаємо дані від бота",
      no_outages: "Без відключень",
      not_published: "Ще не опубліковано",
      possible: "можливе",
      updated: "Оновлено {time}",
      hours: "год",
      minutes: "хв",
      legend_on: "Світло",
      legend_off: "Відключення",
      legend_maybe: "Можливе",
      pick_entity: "Оберіть сенсор «Світло» черги Ukraine Energy",
      entity: "Сенсор «Світло»",
      title: "Заголовок (необов'язково)",
      show_tomorrow: "Показувати завтра",
      show_intervals: "Показувати години відключень",
    },
  };

  const STATE_ICONS = {
    power_on: "mdi:lightbulb-on",
    outage: "mdi:lightbulb-off-outline",
    possible_outage: "mdi:lightbulb-question-outline",
    emergency: "mdi:transmission-tower-off",
  };

  const lang = (hass) =>
    (hass?.locale?.language || hass?.language || "en").toLowerCase().startsWith("uk")
      ? "uk"
      : "en";

  const fmt = (template, values) =>
    template.replace(/\{(\w+)\}/g, (_, key) => (key in values ? values[key] : ""));

  const esc = (value) =>
    String(value ?? "").replace(/[&<>"']/g, (c) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    })[c]);

  const kyivParts = (date) => {
    const parts = {};
    for (const p of new Intl.DateTimeFormat("en-GB", {
      timeZone: KYIV,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).formatToParts(date)) {
      parts[p.type] = p.value;
    }
    return {
      date: `${parts.year}-${parts.month}-${parts.day}`,
      minute: Number(parts.hour) * 60 + Number(parts.minute),
      time: `${parts.hour}:${parts.minute}`,
    };
  };

  const toMinutes = (text) => {
    const [h, m] = String(text).split(":").map(Number);
    return Number.isFinite(h) && Number.isFinite(m) ? h * 60 + m : null;
  };

  class UkraineEnergyCard extends HTMLElement {
    static getStubConfig(hass) {
      const fromRegistry = Object.values(hass?.entities || {}).find(
        (e) => e.platform === "ukraine_energy" && e.translation_key === "electricity"
      );
      const fromStates = Object.values(hass?.states || {}).find(
        (s) => s.entity_id.startsWith("sensor.") && s.attributes && "today" in s.attributes && "queue" in s.attributes
      );
      return { entity: fromRegistry?.entity_id || fromStates?.entity_id || "" };
    }

    static getConfigForm() {
      return {
        schema: [
          {
            name: "entity",
            required: true,
            selector: {
              entity: { filter: { integration: "ukraine_energy", domain: "sensor", device_class: "enum" } },
            },
          },
          { name: "title", selector: { text: {} } },
          {
            type: "grid",
            name: "",
            schema: [
              { name: "show_tomorrow", selector: { boolean: {} } },
              { name: "show_intervals", selector: { boolean: {} } },
            ],
          },
        ],
        computeLabel: (schema) => {
          const t = I18N[lang(window.document.querySelector("home-assistant")?.hass)];
          return t[schema.name] || schema.name;
        },
      };
    }

    setConfig(config) {
      if (!config || !config.entity) {
        throw new Error(I18N[lang(this._hass)].pick_entity);
      }
      this._config = { show_tomorrow: true, show_intervals: true, ...config };
      this._signature = null;
      this._render();
    }

    set hass(hass) {
      this._hass = hass;
      const stateObj = hass.states[this._config?.entity];
      const signature = [stateObj, lang(hass), hass.themes?.darkMode].join("|");
      if (stateObj !== this._stateObj || signature !== this._signature) {
        this._stateObj = stateObj;
        this._render();
      }
    }

    connectedCallback() {
      this._timer = window.setInterval(() => {
        this._signature = null;
        this._render();
      }, 30000);
    }

    disconnectedCallback() {
      window.clearInterval(this._timer);
    }

    getCardSize() {
      return this._config?.show_tomorrow === false ? 3 : 5;
    }

    getGridOptions() {
      return { columns: 12, min_columns: 6 };
    }

    _duration(minutes, t) {
      const h = Math.floor(minutes / 60);
      const m = Math.round(minutes % 60);
      if (h && m) return `${h} ${t.hours} ${m} ${t.minutes}`;
      if (h) return `${h} ${t.hours}`;
      return `${m} ${t.minutes}`;
    }

    _when(iso, t, now) {
      if (!iso) return null;
      const date = new Date(iso);
      if (Number.isNaN(date.getTime())) return null;
      const target = kyivParts(date);
      const today = kyivParts(now).date;
      const tomorrow = kyivParts(new Date(now.getTime() + 86400000)).date;
      let time = target.time;
      if (target.date !== today && target.date !== tomorrow) {
        time = `${target.date.slice(8, 10)}.${target.date.slice(5, 7)} ${target.time}`;
      }
      const diffMin = Math.max(0, Math.round((date.getTime() - now.getTime()) / 60000));
      return {
        time,
        tomorrow: target.date === tomorrow,
        inText: fmt(t.in, { d: this._duration(diffMin, t) }),
      };
    }

    _phrase(t, key, when) {
      return fmt(t[when.tomorrow ? `${key}_tomorrow` : key], { time: when.time });
    }

    _headline(state, attrs, t, now) {
      const nextOutage = this._when(attrs.next_outage, t, now);
      const powerOn = this._when(attrs.power_on_at, t, now);
      const currentEnd = this._when(attrs.current_end, t, now);
      switch (state) {
        case "outage":
          return {
            title: t.outage,
            sub: powerOn ? `${this._phrase(t, "power_back", powerOn)} · ${powerOn.inText}` : "",
          };
        case "possible_outage":
          return {
            title: t.possible_outage,
            sub: currentEnd ? `${this._phrase(t, "until", currentEnd)} · ${currentEnd.inText}` : "",
          };
        case "power_on":
          if (nextOutage) {
            return {
              title: t.power_on,
              sub: `${this._phrase(t, "next_outage", nextOutage)} · ${nextOutage.inText}`,
            };
          }
          return { title: t.power_on, sub: attrs.tomorrow ? t.no_outages_known : t.no_outages_today };
        case "emergency":
          return { title: t.emergency, sub: t.emergency_hint };
        case "unavailable":
          return { title: t.unavailable, sub: "" };
        default:
          return { title: t.unknown, sub: t.waiting };
      }
    }

    _bar(day, isToday, nowMinute) {
      if (!day || day.status === "unknown") {
        return `<div class="bar empty"></div>`;
      }
      if (day.status === "emergency") {
        return `<div class="bar emergency"></div>`;
      }
      const segments = (day.outages || [])
        .map((o) => {
          const from = toMinutes(o.from);
          const to = toMinutes(o.to);
          if (from === null || to === null || to <= from) return "";
          const left = (from / DAY_MIN) * 100;
          const width = ((to - from) / DAY_MIN) * 100;
          return `<div class="seg ${o.type === "maybe" ? "maybe" : "off"}" style="left:${left}%;width:${width}%"></div>`;
        })
        .join("");
      const marker = isToday
        ? `<div class="now" style="left:${(nowMinute / DAY_MIN) * 100}%"></div>`
        : "";
      return `<div class="bar">${segments}${marker}</div>`;
    }

    _day(label, day, isToday, now, t) {
      const nowParts = kyivParts(now);
      let total = "";
      let details = "";
      if (!day) {
        details = t.not_published;
      } else if (day.status === "emergency") {
        details = t.emergency;
      } else if (day.status === "unknown") {
        details = t.unknown;
      } else if (!(day.outages || []).length) {
        details = t.no_outages;
      } else {
        details = day.outages
          .map((o) => `${esc(o.from)}–${esc(o.to)}${o.type === "maybe" ? ` <span class="muted">(${t.possible})</span>` : ""}`)
          .join(", ");
      }
      if (day && day.status !== "emergency" && day.status !== "unknown") {
        total = day.off_minutes ? this._duration(day.off_minutes, t) : "0";
        if (day.possible_minutes) total += ` <span class="muted">+${this._duration(day.possible_minutes, t)}?</span>`;
      }
      let dateLabel = "";
      if (day?.date) {
        const d = new Date(`${day.date}T12:00:00Z`);
        dateLabel = new Intl.DateTimeFormat(lang(this._hass) === "uk" ? "uk-UA" : "en-GB", {
          day: "numeric",
          month: "long",
          timeZone: "UTC",
        }).format(d);
      }
      return `
        <div class="day">
          <div class="day-head">
            <span class="day-name">${label}${dateLabel ? `<span class="muted">, ${esc(dateLabel)}</span>` : ""}</span>
            <span class="total">${total}</span>
          </div>
          ${this._bar(day, isToday, nowParts.minute)}
          <div class="ticks"><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></div>
          ${this._config.show_intervals ? `<div class="intervals">${details}</div>` : ""}
        </div>`;
    }

    _render() {
      if (!this._config || !this._hass) return;
      if (!this.shadowRoot) this.attachShadow({ mode: "open" });
      const t = I18N[lang(this._hass)];
      const stateObj = this._hass.states[this._config.entity];
      this._signature = [stateObj, lang(this._hass), this._hass.themes?.darkMode].join("|");
      const now = new Date();
      const dark = Boolean(this._hass.themes?.darkMode);

      if (!stateObj) {
        this.shadowRoot.innerHTML = `<ha-card><div class="warning">${esc(t.pick_entity)}: ${esc(this._config.entity)}</div></ha-card>`;
        return;
      }
      const attrs = stateObj.attributes || {};
      const state = stateObj.state;
      const headline = this._headline(state, attrs, t, now);
      const name = this._config.title || attrs.queue_name || attrs.friendly_name || "";
      const subtitle = [attrs.queue_label && attrs.queue ? `${attrs.queue_label} ${attrs.queue}` : "", attrs.company]
        .filter(Boolean)
        .join(" · ");
      const icon = STATE_ICONS[state] || "mdi:transmission-tower";
      const hasMaybe = [attrs.today, attrs.tomorrow].some((d) => (d?.outages || []).some((o) => o.type === "maybe"));
      let updated = "";
      if (attrs.updated_at && !Number.isNaN(new Date(attrs.updated_at).getTime())) {
        const u = kyivParts(new Date(attrs.updated_at));
        const sameDay = u.date === kyivParts(now).date;
        updated = fmt(t.updated, { time: sameDay ? u.time : `${u.date.slice(8, 10)}.${u.date.slice(5, 7)} ${u.time}` });
      }

      this.shadowRoot.innerHTML = `
        <style>
          :host {
            --ue-light: #ffc531;
            --ue-off: ${dark ? "#4a5a78" : "#2e3a4f"};
            --ue-emergency: var(--error-color, #db4437);
            --ue-empty: ${dark ? "rgba(255,255,255,0.08)" : "rgba(0,0,0,0.06)"};
          }
          ha-card { padding: 16px; overflow: hidden; }
          .head { display: flex; align-items: center; gap: 12px; cursor: pointer; }
          .badge {
            flex: none; width: 44px; height: 44px; border-radius: 50%;
            display: flex; align-items: center; justify-content: center;
            background: var(--ue-empty); color: var(--secondary-text-color);
          }
          .badge.power_on { background: var(--ue-light); color: #2e3a4f; }
          .badge.outage { background: var(--ue-off); color: #fff; }
          .badge.possible_outage { background: repeating-linear-gradient(-45deg, var(--ue-light) 0 5px, var(--ue-off) 5px 10px); color: #fff; }
          .badge.emergency { background: var(--ue-emergency); color: #fff; }
          .badge ha-icon { --mdc-icon-size: 24px; }
          .names { min-width: 0; flex: 1; }
          .name { font-size: 16px; font-weight: 500; color: var(--primary-text-color); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
          .subtitle { font-size: 12px; color: var(--secondary-text-color); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
          .status { margin: 14px 0 4px; }
          .status .title { font-size: 22px; font-weight: 600; line-height: 1.2; color: var(--primary-text-color); }
          .status .sub { font-size: 14px; color: var(--secondary-text-color); margin-top: 2px; }
          .day { margin-top: 14px; }
          .day-head { display: flex; justify-content: space-between; align-items: baseline; font-size: 13px; margin-bottom: 6px; color: var(--primary-text-color); }
          .day-name { font-weight: 500; }
          .total { font-variant-numeric: tabular-nums; }
          .muted { color: var(--secondary-text-color); font-weight: 400; }
          .bar {
            position: relative; height: 18px; border-radius: 6px; overflow: hidden;
            background-color: var(--ue-light);
            background-image: repeating-linear-gradient(90deg, transparent 0 calc(100% / 8 - 1px), rgba(0,0,0,0.10) calc(100% / 8 - 1px) calc(100% / 8));
            box-shadow: inset 0 0 0 1px rgba(127,127,127,0.25);
          }
          .bar.empty { background: var(--ue-empty); }
          .bar.emergency { background: repeating-linear-gradient(-45deg, var(--ue-emergency) 0 6px, transparent 6px 12px), var(--ue-empty); }
          .seg { position: absolute; top: 0; bottom: 0; }
          .seg.off { background: var(--ue-off); }
          .seg.maybe { background: repeating-linear-gradient(-45deg, var(--ue-off) 0 4px, transparent 4px 8px); }
          .now { position: absolute; top: -2px; bottom: -2px; width: 2px; margin-left: -1px; background: var(--primary-color, #03a9f4); box-shadow: 0 0 0 1px var(--card-background-color, #fff); }
          .ticks { display: flex; justify-content: space-between; font-size: 10px; color: var(--secondary-text-color); margin-top: 2px; font-variant-numeric: tabular-nums; }
          .intervals { font-size: 13px; color: var(--primary-text-color); margin-top: 4px; line-height: 1.4; font-variant-numeric: tabular-nums; }
          .foot { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 4px 12px; margin-top: 12px; font-size: 11px; color: var(--secondary-text-color); }
          .legend { display: flex; flex-wrap: wrap; gap: 4px 10px; }
          .legend > span, .updated { white-space: nowrap; }
          .legend i { display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 4px; vertical-align: -1px; }
          .legend .l-on { background: var(--ue-light); }
          .legend .l-off { background: var(--ue-off); }
          .legend .l-maybe { background: repeating-linear-gradient(-45deg, var(--ue-off) 0 2px, var(--ue-light) 2px 4px); }
          .warning { color: var(--error-color, #db4437); }
        </style>
        <ha-card>
          <div class="head">
            <div class="badge ${esc(state)}"><ha-icon icon="${icon}"></ha-icon></div>
            <div class="names">
              <div class="name">${esc(name)}</div>
              <div class="subtitle">${esc(subtitle)}</div>
            </div>
          </div>
          <div class="status">
            <div class="title">${esc(headline.title)}</div>
            ${headline.sub ? `<div class="sub">${esc(headline.sub)}</div>` : ""}
          </div>
          ${this._day(t.today, attrs.today, true, now, t)}
          ${this._config.show_tomorrow ? this._day(t.tomorrow, attrs.tomorrow, false, now, t) : ""}
          <div class="foot">
            <span class="legend">
              <span><i class="l-on"></i>${t.legend_on}</span>
              <span><i class="l-off"></i>${t.legend_off}</span>
              ${hasMaybe ? `<span><i class="l-maybe"></i>${t.legend_maybe}</span>` : ""}
            </span>
            <span class="updated">${esc(updated)}</span>
          </div>
        </ha-card>`;

      this.shadowRoot.querySelector(".head")?.addEventListener("click", () => {
        this.dispatchEvent(
          new CustomEvent("hass-more-info", {
            bubbles: true,
            composed: true,
            detail: { entityId: this._config.entity },
          })
        );
      });
    }
  }

  if (!customElements.get(CARD_TYPE)) {
    customElements.define(CARD_TYPE, UkraineEnergyCard);
    window.customCards = window.customCards || [];
    window.customCards.push({
      type: CARD_TYPE,
      name: "Ukraine Energy",
      description: "Power outage timeline for today and tomorrow (Tviy Elektryk bot).",
      preview: true,
      documentationURL: "https://github.com/oleksandr1811/ukraine-energy-ha",
    });
    console.info(`%c UKRAINE-ENERGY-CARD %c ${VERSION} `, "background:#0057b7;color:#fff", "background:#ffd700;color:#000");
  }
})();
