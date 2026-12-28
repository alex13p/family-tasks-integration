// The family's tasks on a wall screen: a card for any Home Assistant dashboard.
//
//   type: custom:family-tasks-wall
//
// Settings, which can all be left out:
//   title: Family tasks
//   people: [person.sam, Robin]      Whose columns to show, instead of everyone with a task
//
// Anyone can walk past a wall, so it never shows private tasks, whoever is signed in there.

const TINTS = ["#9ccbff", "#ffb0ac", "#a9e8cf", "#ffdf8e", "#d3c1ff", "#ffc4e8"];
const UNDO_MS = 6000;

const escape = (text) =>
  String(text ?? "").replace(/[&<>"']/g, (letter) => `&#${letter.charCodeAt(0)};`);
const two = (number) => String(number).padStart(2, "0");
const dayText = (date) =>
  `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())}`;
const inDays = (days) => {
  const date = new Date();
  date.setDate(date.getDate() + days);
  return dayText(date);
};

function nice(when) {
  const day = when.slice(0, 10);
  const near = { [inDays(-1)]: "yesterday", [inDays(0)]: "today", [inDays(1)]: "tomorrow" }[day];
  const [year, month, date] = day.split("-").map(Number);
  const shown =
    near ??
    new Date(year, month - 1, date).toLocaleDateString("en-GB", {
      weekday: "short",
      day: "numeric",
      month: "short",
    });
  return when.length > 10 ? `${shown}, ${when.slice(11, 16)}` : shown;
}

const isPast = (when) =>
  !!when && (when.length > 10 ? new Date(when) < new Date() : when < inDays(0));
const isLate = ({ fields }) => isPast(fields.due);
const isMissed = ({ fields }) => isPast(fields.planned_end || fields.planned_start);
const firstDate = ({ fields }) => [fields.due, fields.planned_start].filter(Boolean).sort()[0];
const needsEveryone = ({ fields }) => fields.everyone && fields.assignees.length > 1;

/** 0 for what cannot wait, 1 for what has a date soon, and 2 for the rest. As in Glance.kt. */
function pressing(task) {
  if (isLate(task) || isMissed(task) || task.fields.priority === "high") return 0;
  return (firstDate(task) ?? "9").slice(0, 10) <= inDays(2) ? 1 : 2;
}
const pressingFirst = (a, b) =>
  pressing(a) - pressing(b) ||
  (firstDate(a) ?? "9").localeCompare(firstDate(b) ?? "9") ||
  a.fields.title.localeCompare(b.fields.title);

const TICK = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>`;
const PLUS = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>`;

const font = (name, file, weight) => `@font-face { font-family: "${name}"; font-weight: ${weight};
  src: url("${new URL(file, import.meta.url)}") format("woff2"); }`;

const STYLE = `
:host { display: block; height: 100%; min-height: 0; }
* { box-sizing: border-box; min-width: 0; }
.wall {
  --bg: #fff6e9; --card: #fff; --ink: #1f1a2e; --mu: #645c7a; --soft: #f3eefc; --line: #8f84ab;
  --bad: #b3201a; --go: #ff5e57; --on: #1f1a2e;
  height: calc(100vh - var(--wall-top, 0px)); padding: 2.2vh; display: grid; gap: 1.8vh;
  grid-template-rows: auto auto 1fr; background: var(--bg); color: var(--ink);
  font: 600 max(15px, 2vh) Wall, Manrope, system-ui, sans-serif; position: relative;
  overflow: hidden; -webkit-tap-highlight-color: transparent;
}
.wall.dark {
  --bg: #110e22; --card: #1d1934; --ink: #f3efff; --mu: #b3acd0; --soft: #2d2747; --line: #7d74a3;
  --bad: #ff9c96; color-scheme: dark;
}
h1, h2 { font: 800 1em WallHead, "Bricolage Grotesque", system-ui, sans-serif; margin: 0; }
h1 { font-size: 2em; flex: 1; }
header, .rooms, h2, li, .choice, .form { display: flex; align-items: center; gap: .6em; }
button, input, select { font: inherit; color: inherit; border: 0; border-radius: .9em; }
button { cursor: pointer; background: var(--soft); padding: .7em 1em; min-height: 44px;
  transition: transform .25s cubic-bezier(.3, 1.6, .6, 1); }
button:active { transform: scale(.94); }
:focus-visible { outline: 3px solid #8a5cf6; outline-offset: 2px; }
.go { background: var(--go); color: var(--on); font-weight: 800; }
svg { width: 1.5em; height: 1.5em; fill: none; stroke: currentColor; stroke-width: 3;
  stroke-linecap: round; stroke-linejoin: round; display: block; }
.rooms { overflow-x: auto; scrollbar-width: none; padding: 3px; }
.rooms button { background: var(--card); white-space: nowrap; }
.rooms button[aria-pressed="true"], .choice button[aria-pressed="true"] {
  background: var(--ink); color: var(--bg); }
.rooms b { margin-left: .5em; color: var(--mu); }
.rooms button[aria-pressed="true"] b { color: inherit; }
.people { display: grid; grid-auto-flow: column; grid-auto-columns: 1fr; gap: 1.8vh; min-height: 0; }
section { background: var(--card); border-radius: 2.8vh; overflow: hidden; display: flex;
  flex-direction: column; min-height: 0; box-shadow: 0 1.2vh 3vh #1f1a2e14; }
h2 { font-size: 1.25em; padding: .6em .8em; color: #1f1a2e; }
h2 span { margin-left: auto; }
h2 img { width: 1.7em; height: 1.7em; margin: -.3em 0; border-radius: 50%; object-fit: cover; }
ul { list-style: none; margin: 0; padding: .3em .5em; overflow-y: auto; flex: 1; }
li { padding: .2em 0; }
li + li { border-top: 2px solid var(--soft); }
li button { flex: none; background: none; padding: .5em; }
li i { display: grid; place-items: center; width: 1.9em; height: 1.9em; border-radius: .6em;
  border: 3px solid var(--line); color: transparent; }
li.done i { background: #22cfa4; border-color: #22cfa4; color: #1f1a2e; }
li.done strong { text-decoration: line-through; color: var(--mu); }
strong { display: block; font-weight: 700; overflow-wrap: anywhere; }
small { color: var(--mu); font-size: .85em; }
small.bad { color: var(--bad); font-weight: 700; }
.empty { padding: 1.2em .5em; color: var(--mu); text-align: center; }
.back { position: absolute; inset: 0; background: #1f1a2e99; display: grid; place-items: center;
  padding: 2vh; z-index: 1; }
.sheet { background: var(--bg); border-radius: 2.8vh; padding: 1.4em; width: min(620px, 100%);
  max-height: 100%; overflow-y: auto; display: grid; gap: 1em; }
.sheet input { background: var(--card); border: 2px solid var(--line); padding: .8em; width: 100%; }
.choice { flex-wrap: wrap; }
.note { position: absolute; bottom: 3vh; left: 50%; transform: translateX(-50%); z-index: 2;
  background: #1f1a2e; color: #fff; border-radius: 1.2em; padding: .5em .6em .5em 1.2em;
  display: flex; align-items: center; gap: 1em; max-width: 90%; box-shadow: 0 0 0 2px #7d74a3; }
.note:not(:has(button)) { padding: .9em 1.2em; }
.note button { background: #ffc23d; color: #1f1a2e; }
.problem { grid-row: 2 / 4; place-self: center; text-align: center; color: var(--mu); }
@media (max-aspect-ratio: 1/1) {
  .wall { height: auto; min-height: calc(100vh - var(--wall-top, 0px)); overflow: visible; }
  .people { grid-auto-flow: row; }
  .note, .back { position: fixed; }
}
@media (prefers-reduced-motion: reduce) { button { transition: none; } }
`;

class FamilyTasksWall extends HTMLElement {
  #hass;
  #config = {};
  #tasks = new Map();
  #info;
  #seq = 0;
  #room = "";
  #sheet;
  /** Ticked here a moment ago, with the columns where that was. They stay, crossed out, for undoing. */
  #ticked = new Map();
  #note;
  #problem = "";
  #stop;
  #busy = false;
  #again = false;
  #clock;
  #fit = () => {
    // Below the top bar of the dashboard, if that is shown.
    const top = Math.max(0, this.getBoundingClientRect().top);
    this.style.setProperty("--wall-top", `${top}px`);
  };

  constructor() {
    super();
    this.attachShadow({ mode: "open" }).innerHTML =
      `<style>${STYLE}</style><div class="wall"></div>`;
    this.shadowRoot.addEventListener("click", (event) => this.#press(event));
    this.shadowRoot.addEventListener("submit", (event) => {
      event.preventDefault();
      this.#add();
    });
    this.shadowRoot.addEventListener("keydown", ({ key }) => {
      if (key === "Escape" && this.#sheet) this.#show(undefined);
    });
    if (!document.getElementById("family-tasks-fonts")) {
      const style = document.createElement("style");
      style.id = "family-tasks-fonts";
      style.textContent =
        font("Wall", "manrope.woff2", "600 800") + font("WallHead", "bricolage.woff2", "800");
      document.head.append(style);
    }
  }

  setConfig(config) {
    this.#config = config;
    if (this.#info) this.#draw();
  }
  getCardSize() {
    return 12;
  }
  getGridOptions() {
    return { columns: "full", rows: "auto" };
  }
  static getStubConfig() {
    return {};
  }

  set hass(hass) {
    const before = this.#hass;
    this.#hass = hass;
    if (!before) this.#connect();
    else if (before.states["sun.sun"]?.state !== hass.states["sun.sun"]?.state) this.#paint();
  }

  connectedCallback() {
    if (this.#hass) this.#connect();
    window.addEventListener("resize", this.#fit);
    // Dates move on by themselves.
    this.#clock = setInterval(() => this.#sheet || this.#draw(), 60_000);
  }
  disconnectedCallback() {
    window.removeEventListener("resize", this.#fit);
    clearInterval(this.#clock);
    this.#stop?.then((stop) => stop()).catch(() => {});
    this.#stop = undefined;
  }

  /** Listens for changes. Home Assistant listens again by itself after a lost connection. */
  #connect() {
    if (this.#stop || !this.isConnected) return;
    const { connection } = this.#hass;
    this.#paint();
    const listen = connection.subscribeMessage(() => this.#fetch(), {
      type: "family_tasks/subscribe",
    });
    const refetch = () => this.#fetch();
    connection.addEventListener("ready", refetch);
    this.#stop = listen.then((stop) => () => {
      connection.removeEventListener("ready", refetch);
      return stop();
    });
    this.#stop.catch(() => {});
    this.#fetch();
  }

  #ask(type, data = {}) {
    return this.#hass.connection.sendMessagePromise({ type: `family_tasks/${type}`, ...data });
  }

  async #fetch() {
    if (this.#busy) return void (this.#again = true);
    this.#busy = true;
    try {
      this.#info = await this.#ask("info");
      let news = await this.#ask("changes", { since: this.#seq });
      if (news.seq < this.#seq) {
        // Home Assistant was put back from an older backup.
        this.#tasks.clear();
        news = await this.#ask("changes", { since: 0 });
      }
      this.#seq = news.seq;
      for (const task of news.tasks) this.#tasks.set(task.id, task);
      for (const id of news.gone) this.#tasks.delete(id);
      this.#problem = "";
    } catch (error) {
      this.#problem = error?.message || "Home Assistant cannot be reached.";
      setTimeout(() => this.isConnected && this.#fetch(), 15_000);
    }
    this.#busy = false;
    if (this.#again) {
      this.#again = false;
      return this.#fetch();
    }
    // A form that is being filled in stays as it is.
    if (!this.#sheet) this.#draw();
  }

  // What to show

  #open() {
    const isWaiting = ({ fields: { waiting, waiting_task } }) => {
      if (waiting !== "task") return !!waiting;
      const other = this.#tasks.get(waiting_task);
      return !!other && !other.deleted && !other.done;
    };
    return [...this.#tasks.values()]
      .filter(
        (task) =>
          !task.deleted &&
          !task.fields.private &&
          !task.fields.kind &&
          !task.fields.someday &&
          !isWaiting(task) &&
          (!task.done || this.#ticked.has(task.id)),
      )
      .sort(pressingFirst);
  }

  #isTicked(task, column) {
    const columns = this.#ticked.get(task.id);
    return !!columns && (!needsEveryone(task) || columns.has(column));
  }

  #columns() {
    const tasks = this.#open().filter(({ fields }) => !this.#room || fields.area === this.#room);
    const wanted = this.#config.people;
    const people = this.#info.people.filter(
      ({ id, name, entity_id }) =>
        (!wanted || wanted.includes(entity_id) || wanted.includes(name)) &&
        // Without a choice, only people who have something to do. A person can be a login only.
        (wanted || this.#open().some(({ fields }) => fields.assignees.includes(id))),
    );
    const columns = people.map(({ id, name, picture }) => ({
      id,
      name,
      picture: picture?.url,
      tint: TINTS[this.#info.people.findIndex((person) => person.id === id) % TINTS.length],
      tasks: tasks.filter(
        (task) =>
          task.fields.assignees.includes(id) && (!(id in task.ticks) || this.#isTicked(task, id)),
      ),
    }));
    const anyone = tasks.filter(({ fields }) => !fields.assignees.length);
    return [...columns, { id: "", name: "Anyone", tint: "#e4d9ff", tasks: anyone }];
  }

  #row(task, person) {
    const { fields, id } = task;
    const room = this.#info.areas.find((area) => area.id === fields.area)?.name;
    const done = this.#isTicked(task, person);
    const bad = isLate(task) || isMissed(task);
    const date = isLate(task)
      ? `Overdue, ${nice(fields.due)}`
      : isMissed(task)
        ? "Needs a new date"
        : fields.due
          ? `Due ${nice(fields.due)}`
          : fields.planned_start && nice(fields.planned_start);
    const detail = [date, !this.#room && room].filter(Boolean).join(" · ");
    return `<li class="${done ? "done" : ""}">
      <button data-tick="${escape(id)}" data-person="${escape(person)}"
        aria-label="Done: ${escape(fields.title)}"><i>${TICK}</i></button>
      <div><strong>${escape(fields.title)}</strong>
        ${detail ? `<small class="${bad ? "bad" : ""}">${escape(detail)}</small>` : ""}</div></li>`;
  }

  #paint() {
    const wall = this.shadowRoot.querySelector(".wall");
    const sun = this.#hass.states["sun.sun"]?.state;
    const dark = sun ? sun === "below_horizon" : this.#hass.themes?.darkMode;
    wall.classList.toggle("dark", !!dark);
    return wall;
  }

  #draw() {
    const wall = this.#paint();
    this.#fit();
    const title = `<header><h1>${escape(this.#config.title ?? "Family tasks")}</h1>`;
    if (!this.#info) {
      const words = this.#problem || "Getting the tasks…";
      wall.innerHTML = `${title}</header><p class="problem">${escape(words)}</p>`;
      return;
    }
    const scrolled = [...wall.querySelectorAll("ul")].map((list) => list.scrollTop);
    const across = wall.querySelector(".rooms")?.scrollLeft ?? 0;
    const open = this.#open().filter((task) => !task.done);
    const rooms = this.#info.areas
      .map(({ id, name }) => ({
        id,
        name,
        count: open.filter(({ fields }) => fields.area === id).length,
      }))
      .filter(({ id, count }) => count || id === this.#room);
    const chip = ({ id, name, count }) =>
      `<button data-room="${escape(id)}" aria-pressed="${id === this.#room}">${escape(name)}<b>${count}</b></button>`;
    wall.innerHTML = `${title}
        ${this.#problem ? `<small class="bad">Not connected. Trying again.</small>` : ""}
        <button class="go" data-do="add" aria-label="Add a task">${PLUS}</button></header>
      <div class="rooms">${[{ id: "", name: "Every room", count: open.length }, ...rooms].map(chip).join("")}</div>
      <div class="people">${this.#columns()
        .map(
          ({ id, name, picture, tint, tasks }) => `<section aria-label="${escape(name)}">
          <h2 style="background:${tint}">${picture ? `<img src="${escape(picture)}" alt="">` : ""}${escape(name)}
            <span>${tasks.filter((task) => !this.#isTicked(task, id)).length}</span></h2>
          <ul>${tasks.map((task) => this.#row(task, id)).join("") || `<li class="empty">Nothing to do</li>`}</ul>
        </section>`,
        )
        .join("")}</div>
      ${this.#sheet ? `<div class="back" data-do="close">${this.#sheetText()}</div>` : ""}
      ${this.#note ? `<div class="note" role="status">${escape(this.#note.text)}${this.#note.undo ? `<button data-do="undo">Undo</button>` : ""}</div>` : ""}`;
    wall.querySelectorAll("ul").forEach((list, index) => (list.scrollTop = scrolled[index] ?? 0));
    wall.querySelector(".rooms").scrollLeft = across;
  }

  #show(sheet) {
    this.#sheet = sheet;
    this.#draw();
    this.shadowRoot.querySelector(".sheet input, .sheet button")?.focus();
  }

  #choices(name, options, chosen) {
    return `<div class="choice">${options
      .map(
        ([id, label]) =>
          `<button type="button" data-${name}="${escape(id)}" aria-pressed="${id === chosen}">${escape(label)}</button>`,
      )
      .join("")}</div>`;
  }

  #sheetText() {
    const { kind, task, title, who, area } = this.#sheet;
    const people = this.#info.people.map(({ id, name }) => [id, name]);
    if (kind === "who") {
      return `<div class="sheet" role="dialog" aria-label="Who did it?"><h1>Who did it?</h1>
        <div>${escape(task.fields.title)}</div>${this.#choices("did", [...people, ["", "Someone else"]])}
        <button data-do="cancel">Cancel</button></div>`;
    }
    const areas = this.#info.areas.map(({ id, name }) => [id, name]);
    return `<form class="sheet" role="dialog" aria-label="Add a task"><h1>Add a task</h1>
      <input id="title" maxlength="200" placeholder="What needs doing?" aria-label="What needs doing?"
        autocomplete="off" value="${escape(title)}" />
      <div>Who</div>${this.#choices("who", [...people, ["", "Anyone"]], who)}
      <div>Where</div>${this.#choices("area", [["", "Whole house"], ...areas], area)}
      <div class="form"><button class="go">Add task</button>
        <button type="button" data-do="cancel">Cancel</button></div></form>`;
  }

  // What can be pressed

  #press(event) {
    const button = event.target.closest("button");
    if (!button) {
      // Beside the sheet, not on it.
      if (event.target.dataset?.do === "close") this.#show(undefined);
      return;
    }
    const { tick, person, room, did, who, area, do: action } = button.dataset;
    if (tick !== undefined) return this.#tick(tick, person);
    if (did !== undefined) {
      const { task } = this.#sheet;
      this.#sheet = undefined;
      return this.#finish(task, did);
    }
    if (room !== undefined) {
      this.#room = room;
      return this.#draw();
    }
    if (who !== undefined || area !== undefined) {
      const title = this.shadowRoot.getElementById("title").value;
      this.#sheet = { ...this.#sheet, title, ...(who === undefined ? { area } : { who }) };
      return this.#draw();
    }
    if (action === "add") this.#show({ kind: "add", title: "", who: "", area: this.#room });
    if (action === "cancel") this.#show(undefined);
    if (action === "undo") this.#undo();
  }

  #tick(id, person) {
    const task = this.#tasks.get(id);
    if (!task || this.#isTicked(task, person)) return;
    if (person) return this.#finish(task, person);
    this.#show({ kind: "who", task });
  }

  async #finish(task, person) {
    const { id, occurrence, seq } = task;
    const by = { person: person || null };
    navigator.vibrate?.(15);
    this.#ticked.set(id, new Set(this.#ticked.get(id)).add(person));
    this.#say(`${task.fields.title}: done`, { type: "reopen", task_id: id, occurrence, ...by });
    try {
      await this.#apply({ type: "complete", task_id: id, occurrence, base: seq, ...by });
    } catch (error) {
      this.#ticked.delete(id);
      this.#say(error?.message || "That did not work.");
    }
  }

  async #undo() {
    const { undo } = this.#note;
    this.#ticked.delete(undo.task_id);
    try {
      await this.#apply({ ...undo, base: this.#tasks.get(undo.task_id).seq });
      this.#say("Put back");
    } catch (error) {
      this.#say(error?.message || "That did not work.");
    }
  }

  async #add() {
    const title = this.shadowRoot.getElementById("title").value.trim();
    if (!title) return;
    const { who, area } = this.#sheet;
    const fields = { title, area, assignees: who ? [who] : [], anyone: !who };
    const button = this.shadowRoot.querySelector("form .go");
    button.disabled = true;
    try {
      await this.#apply({ type: "create", task_id: crypto.randomUUID(), base: 0, fields });
      this.#sheet = undefined;
      this.#say("Added");
    } catch (error) {
      button.disabled = false;
      this.#say(error?.message || "That did not work.");
    }
  }

  async #apply(operation) {
    const answer = await this.#ask("apply", {
      operation: { op_id: crypto.randomUUID(), ...operation },
    });
    await this.#fetch();
    return answer;
  }

  #say(text, undo) {
    clearTimeout(this.#note?.timer);
    const note = { text, undo };
    note.timer = setTimeout(() => {
      if (this.#note !== note) return;
      this.#note = undefined;
      this.#ticked.clear();
      if (!this.#sheet) this.#draw();
    }, UNDO_MS);
    this.#note = note;
    if (this.#sheet) this.#sheet.title = this.shadowRoot.getElementById("title")?.value;
    this.#draw();
  }
}

if (!customElements.get("family-tasks-wall")) {
  customElements.define("family-tasks-wall", FamilyTasksWall);
  (window.customCards ??= []).push({
    type: "family-tasks-wall",
    name: "Family tasks wall",
    description: "Everyone's tasks side by side, for a wall screen.",
  });
}
