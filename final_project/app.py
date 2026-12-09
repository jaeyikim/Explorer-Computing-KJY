"""댄스동아리 연습 시간표 편성기

이 파일이 있는 폴더의 터미널에서 실행합니다.
    python -m streamlit run app.py

드래그 시간표에는 Streamlit 1.52 이상이 필요합니다.
    python -m pip install "streamlit>=1.52" pandas

연습 기간과 후보 시간을 정하고 곡과 멤버의 응답을 입력하면 두 편성안을 비교할 수 있습니다.
입력 조건과 확정 일정은 현재 웹 세션에 저장되며, 확정 시간표는 CSV로 받을 수 있습니다.
"""

import io
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from heapq import heappop, heappush
from html import escape

import pandas as pd
import streamlit as st


TITLE = "댄스동아리 연습 시간표 편성기"
DAYS = "월화수목금토일"
START_TIMES = [f"{hour:02d}:00" for hour in range(24)]
STATUS_OPTIONS = ["미응답", "가능", "불가"]
FULL_FIRST = "전원 연습 우선"
COVERAGE_FIRST = "여러 곡 연습 우선"
STRATEGIES = [FULL_FIRST, COVERAGE_FIRST]
SONG_COLUMNS = ["곡", "멤버", "목표 횟수", "부분 연습 허용", "최소 인원"]
SCHEDULE_COLUMNS = ["시간", "곡", "연습 유형", "참석 인원", "참석 가능 멤버", "고정"]


# 날짜 선택, 후보 시간과 멤버 응답에 같은 드래그 격자를 사용합니다.
GRID_HTML = '<div class="rehearsal-grid"><table></table></div>'
GRID_CSS = """
.rehearsal-grid {
    overflow: auto; max-height: 445px; border: 1px solid var(--st-border-color, #d4dbe5);
    border-radius: 8px; color: var(--st-text-color); font: inherit;
}
.rehearsal-grid table { width: 100%; border-spacing: 0; user-select: none; }
.rehearsal-grid th {
    background: var(--st-secondary-background-color, #f3f5f7);
    padding: .35rem .45rem; min-width: 4.2rem; white-space: nowrap; font-size: .88rem;
}
.rehearsal-grid thead th { position: sticky; top: 0; z-index: 2; }
.rehearsal-grid tr th:first-child { position: sticky; left: 0; z-index: 1; }
.rehearsal-grid thead th:first-child { z-index: 3; }
.rehearsal-grid td { padding: 2px; }
.rehearsal-grid button {
    width: 100%; min-width: 3.5rem; min-height: 1.8rem; padding: 0 .2rem;
    font: inherit; font-size: .88rem; cursor: pointer; touch-action: none;
    color: var(--st-text-color); background: var(--st-background-color);
    border: 1px solid var(--st-border-color, #d4dbe5); border-radius: 4px;
}
.rehearsal-grid button:focus-visible { outline: 2px solid var(--st-primary-color); outline-offset: -2px; }
.rehearsal-grid button[data-value="선택"],
.rehearsal-grid button[data-value="가능"] { background: #d6f3e4; color: #144f39; border-color: #87c5a7; }
.rehearsal-grid button[data-value="불가"] { background: #fbe4e7; color: #862734; border-color: #dba6ac; }
.rehearsal-grid button:disabled { background: var(--st-secondary-background-color); opacity: .5; cursor: default; }
"""
GRID_JS = """
export default function ({ parentElement, data, setTriggerValue }) {
    const box = parentElement.querySelector(".rehearsal-grid");
    const table = box.querySelector("table");
    const buttons = new Map();
    const saved = { ...data.values };
    table.replaceChildren();
    table.setAttribute("aria-label", data.label);

    function heading(row, title, scope) {
        const th = document.createElement("th");
        th.textContent = title;
        th.scope = scope;
        row.append(th);
    }

    function paint(button, value) {
        button.dataset.value = value;
        button.textContent = button.dataset.text || (value === "불가" ? "×" : value ? "✓" : "");
        button.title = button.dataset.label + " · " + (value || data.emptyLabel);
        button.setAttribute("aria-label", button.title);
        button.setAttribute("aria-pressed", String(Boolean(value)));
    }

    const header = table.createTHead().insertRow();
    heading(header, data.corner, "col");
    data.columns.forEach(label => heading(header, label, "col"));
    const body = table.createTBody();
    const cells = data.rows.map((row, r) => {
        const tr = body.insertRow();
        heading(tr, row.label, "row");
        return row.cells.map((cell, c) => {
            const button = document.createElement("button");
            button.type = "button";
            button.dataset.row = r;
            button.dataset.col = c;
            tr.insertCell().append(button);
            if (!cell) {
                button.disabled = true;
                button.textContent = "–";
                button.setAttribute("aria-label", "선택할 수 없는 칸");
                return button;
            }
            button.dataset.id = cell.id;
            button.dataset.label = cell.label;
            button.dataset.text = cell.text || "";
            buttons.set(cell.id, button);
            paint(button, saved[cell.id] || "");
            return button;
        });
    });

    let start = null, last = null, pointer = null, mark = "", edits = {};
    function markFor(button) {
        if (data.mark !== "toggle") return data.mark;
        return saved[button.dataset.id] ? "" : "선택";
    }

    function restore() {
        for (const id of Object.keys(edits)) paint(buttons.get(id), saved[id] || "");
        edits = {};
    }

    function commit(changes) {
        for (const [id, value] of Object.entries(changes)) {
            if (value) saved[id] = value;
            else delete saved[id];
        }
        // 빠르게 여러 번 바꿔도 마지막 이벤트에 이 격자의 현재 선택을 담습니다.
        setTriggerValue("selection", { ...saved });
    }

    function preview(end) {
        if (!end || end === last) return;
        last = end;
        restore();
        const r1 = +start.dataset.row, r2 = +end.dataset.row;
        const c1 = +start.dataset.col, c2 = +end.dataset.col;
        for (let r = Math.min(r1, r2); r <= Math.max(r1, r2); r++) {
            for (let c = Math.min(c1, c2); c <= Math.max(c1, c2); c++) {
                const button = cells[r][c];
                const id = button.dataset.id;
                if (!button.disabled && (saved[id] || "") !== mark) {
                    edits[id] = mark;
                    paint(button, mark);
                }
            }
        }
    }

    box.onpointerdown = event => {
        const button = event.target.closest("button[data-id]");
        if (event.button !== 0 || pointer !== null || !button) return;
        event.preventDefault();
        button.focus({ preventScroll: true });
        pointer = event.pointerId;
        box.setPointerCapture(pointer);
        mark = markFor(button);
        start = button;
        preview(button);
    };
    box.onpointermove = event => {
        if (event.pointerId !== pointer) return;
        const root = box.getRootNode();
        const hit = root.elementFromPoint
            ? root.elementFromPoint(event.clientX, event.clientY)
            : event.target;
        const button = hit?.closest("button");
        if (button && box.contains(button)) preview(button);
    };
    box.onpointerup = event => {
        if (event.pointerId !== pointer) return;
        pointer = start = last = null;
        const changes = edits;
        edits = {};
        if (Object.keys(changes).length) commit(changes);
    };
    box.onpointercancel = box.onlostpointercapture = event => {
        if (event.pointerId !== pointer) return;
        pointer = start = last = null;
        restore();
    };
    box.onclick = event => {
        // 키보드 Enter나 Space로 한 칸을 선택합니다.
        const button = event.target.closest("button[data-id]");
        if (event.detail !== 0 || !button) return;
        const value = markFor(button);
        paint(button, value);
        commit({ [button.dataset.id]: value });
    };
}
"""

REHEARSAL_GRID = (
    st.components.v2.component("rehearsal_drag_grid", html=GRID_HTML, css=GRID_CSS, js=GRID_JS)
    if hasattr(st.components, "v2") else None
)


def clean_text(value):
    return "" if pd.isna(value) else str(value).strip()


def read_songs(table):
    """입력 표를 편성에 사용하는 곡 목록으로 변환합니다."""
    songs = {}
    for row in table.to_dict("records"):
        name = clean_text(row["곡"])
        members = tuple(
            dict.fromkeys(
                item.strip() for item in clean_text(row["멤버"]).split(",") if item.strip()
            )
        )
        if not name and not members:
            continue
        if not name or not members:
            raise ValueError("모든 행에 곡 이름과 멤버를 입력해 주세요.")
        if name in songs:
            raise ValueError(f"곡 이름이 중복됐어요. {name}")
        goal = 1 if pd.isna(row["목표 횟수"]) else row["목표 횟수"]
        if int(goal) != goal or goal < 1:
            raise ValueError(f"{name}의 목표 횟수에 1 이상의 정수를 입력해 주세요.")
        partial = row["부분 연습 허용"]
        minimum = row["최소 인원"] if pd.notna(partial) and bool(partial) else len(members)
        if pd.isna(minimum) or int(minimum) != minimum or not 1 <= minimum <= len(members):
            raise ValueError(f"{name}의 최소 인원을 1~{len(members)}명으로 입력해 주세요.")
        songs[name] = {"members": members, "goal": int(goal), "minimum": int(minimum)}
    return songs


def candidate_times(songs, slots, responses):
    """곡 × 시간별로 확정 응답만 세고 연습 후보인지 판단합니다."""
    candidates = {name: {} for name in songs}
    for name, song in songs.items():
        for slot in slots:
            members = song["members"]
            # 미응답인 사람은 참석 인원에 포함하지 않고 결과 표에서 따로 표시합니다.
            present = tuple(m for m in members if responses.get((m, slot)) == "가능")
            absent = tuple(m for m in members if responses.get((m, slot)) == "불가")
            missing = tuple(m for m in members if m not in present and m not in absent)
            reasons = []
            if len(present) < song["minimum"]:
                if len(present) + len(missing) >= song["minimum"]:
                    reasons.append("응답 미확인으로 최소 인원 미달")
                else:
                    reasons.append("최소 참석 인원 미달")
            candidates[name][slot] = {
                "present": present,
                "absent": absent,
                "missing": missing,
                "total": len(members),
                "full": len(present) == len(members),
                "reasons": reasons,
            }
    return candidates


@dataclass
class FlowEdge:
    target: int
    reverse: int
    capacity: int
    cost: int


def add_edge(graph, start, end, capacity, cost=0):
    edge = FlowEdge(end, len(graph[end]), capacity, cost)
    graph[end].append(FlowEdge(start, len(graph[start]), 0, -cost))
    graph[start].append(edge)
    return edge


def add_best_path(graph, source, sink, potential):
    """배정 점수를 높이는 경로를 찾아 1회 배정합니다."""
    distances = [float("inf")] * len(graph)
    previous = [None] * len(graph)
    distances[source] = 0
    queue = [(0, source)]
    while queue:
        distance, node = heappop(queue)
        if distance != distances[node]:
            continue
        for index, edge in enumerate(graph[node]):
            if not edge.capacity:
                continue
            updated = distance + edge.cost + potential[node] - potential[edge.target]
            if updated < distances[edge.target]:
                distances[edge.target] = updated
                previous[edge.target] = (node, index)
                heappush(queue, (updated, edge.target))

    if distances[sink] + potential[sink] - potential[source] >= 0:
        return False

    # 다음 탐색에서 역방향 간선으로 기존 배정을 바꿀 수 있게 합니다.
    for node, distance in enumerate(distances):
        if distance < float("inf"):
            potential[node] += distance
    node = sink
    while node != source:
        start, index = previous[node]
        edge = graph[start][index]
        edge.capacity -= 1
        graph[node][edge.reverse].capacity += 1
        node = start
    return True


def optimize_schedule(options, remaining, fixed_counts, strategy):
    """후보 시간과 곡을 연결하고, 목표 횟수를 한도로 최적 배정을 구합니다."""
    if not options:
        return {}
    count = len(options)
    # 상위 기준 1점이 하위 기준을 모두 합친 것보다 크게 가중치를 정합니다.
    session_weight = 1000 * count + 1
    second_weight = (count + 1) * session_weight
    first_weight = (count + 1) * second_weight
    full_weight, coverage_weight = (
        (first_weight, second_weight) if strategy == FULL_FIRST else (second_weight, first_weight)
    )
    slot_nodes = {slot: i for i, slot in enumerate(options, start=1)}
    names = dict.fromkeys(name for choices in options.values() for name, _ in choices)
    song_nodes = {name: i for i, name in enumerate(names, start=count + 1)}
    source, sink = 0, count + len(song_nodes) + 1
    graph = [[] for _ in range(sink + 1)]
    potential = [0] * len(graph)
    assignments = []

    for slot, choices in options.items():
        start = slot_nodes[slot]
        add_edge(graph, source, start, 1)  # 같은 시간에는 한 곡만 선택할 수 있습니다.
        for name, option in choices:
            end = song_nodes[name]
            attendance = round(1000 * len(option["present"]) / option["total"])
            reward = session_weight + attendance + full_weight * option["full"]
            edge = add_edge(graph, start, end, 1, -reward)
            assignments.append((slot, name, edge))
            potential[end] = min(potential[end], -reward)

    for name, node in song_nodes.items():
        capacity = remaining[name]
        if not fixed_counts[name]:
            # 곡에 첫 연습을 배정하는 한 번만 연습 곡 수를 늘립니다.
            add_edge(graph, node, sink, 1, -coverage_weight)
            potential[sink] = min(potential[sink], potential[node] - coverage_weight)
            capacity -= 1
        if capacity:
            add_edge(graph, node, sink, capacity)
            potential[sink] = min(potential[sink], potential[node])

    while add_best_path(graph, source, sink, potential):
        pass
    return {slot: name for slot, name, edge in assignments if edge.capacity == 0}


@st.cache_data(show_spinner=False, max_entries=32)
def best_schedules(songs, slots, candidates, fixed):
    """고정 배정을 반영한 후 화면의 편성안 이름을 키로 배정 결과를 반환합니다."""
    fixed_counts = Counter(fixed.values())
    for slot, name in fixed.items():
        option = candidates.get(name, {}).get(slot)
        label = slot_label(slot)
        if option is None:
            raise ValueError(f"{label}에 고정한 {name}의 시간 또는 곡 정보가 삭제됐어요.")
        if option["reasons"]:
            reason = ", ".join(option["reasons"])
            raise ValueError(f"{label}에 {name}을(를) 고정할 수 없어요. {reason}")
        if fixed_counts[name] > songs[name]["goal"]:
            raise ValueError(f'{name}의 고정 횟수가 목표인 {songs[name]["goal"]}회를 초과해요.')

    remaining = {name: song["goal"] - fixed_counts[name] for name, song in songs.items()}
    options = {}
    for slot in slots:
        if slot in fixed:
            continue
        choices = [
            (name, candidates[name][slot])
            for name in songs
            if remaining[name] > 0 and not candidates[name][slot]["reasons"]
        ]
        if choices:
            options[slot] = choices

    plans = {}
    for strategy in STRATEGIES:
        arranged = optimize_schedule(options, remaining, fixed_counts, strategy)
        arranged.update(fixed)
        plans[strategy] = {slot: arranged[slot] for slot in slots if slot in arranged}
    return plans


def day_label(day):
    return f"{day:%m/%d}({DAYS[day.weekday()]})"


def slot_label(slot):
    day_text, clock = slot.split()
    day = date.fromisoformat(day_text)
    hour = int(clock.split(":")[0])
    return f"{day:%Y}/" + day_label(day) + f" {clock}–{hour + 1:02d}:00"


def schedule_table(schedule, candidates, fixed=()):
    rows = []
    for slot, name in schedule.items():
        option = candidates.get(name, {}).get(slot)
        kind = "재확인 필요"
        attendance = "—"
        people = "—"
        if option is not None:
            if not option["reasons"]:
                kind = "전원 연습" if option["full"] else "부분 연습"
            attendance = f'{len(option["present"])}/{option["total"]}명'
            people = ", ".join(option["present"]) or "—"
        rows.append([slot_label(slot), name, kind, attendance, people,
                     "고정" if slot in fixed else ""])
    return pd.DataFrame(rows, columns=SCHEDULE_COLUMNS)


def song_totals(songs, schedule, candidates):
    table = pd.DataFrame(
        [{"곡": name, "목표": song["goal"]} for name, song in songs.items()]
    ).set_index("곡")
    # 편성 결과를 곡별로 집계합니다.
    table["배정"] = pd.Series(list(schedule.values()), dtype=str).value_counts()
    full_names = [name for slot, name in schedule.items() if candidates[name][slot]["full"]]
    table["전원 연습"] = pd.Series(full_names, dtype=str).value_counts()
    table = table.fillna(0).astype(int)
    table["부분 연습"] = table["배정"] - table["전원 연습"]
    table["남은 목표"] = table["목표"] - table["배정"]
    return table


def show_changes(old, new):
    rows = [
        [slot_label(slot), old.get(slot, "—"), new.get(slot, "—")]
        for slot in sorted(old.keys() | new.keys()) if old.get(slot) != new.get(slot)
    ]
    if rows:
        st.dataframe(pd.DataFrame(rows, columns=["시간", "변경 전", "변경 후"]),
                     hide_index=True)
    else:
        st.caption("변경된 배정이 없어요.")


def read_availability(data, members, slots):
    """업로드한 CSV를 검증한 뒤 (멤버, 시간)별 응답을 반환합니다."""
    try:
        decoded = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        decoded = data.decode("cp949")
    table = pd.read_csv(io.StringIO(decoded), dtype=str, keep_default_na=False)
    table.columns = [column.strip() for column in table.columns]
    if table.columns.duplicated().any():
        raise ValueError("CSV에 같은 열 이름이 여러 개 있어요.")
    if "멤버" not in table or len(table.columns) < 2 or table.empty:
        raise ValueError("'멤버' 열과 시간 열이 있는 입력 양식을 사용해 주세요.")
    columns = [column for column in table if column != "멤버"]
    slot_by_header = {}
    for column in columns:
        if column in slots:
            slot_by_header[column] = column
            continue
        # 이전 양식의 요일과 시각으로 현재 선택에서 날짜를 한 건만 찾을 때 연결합니다.
        matches = []
        for slot in slots:
            day_text, clock = slot.split()
            if column == f"{DAYS[date.fromisoformat(day_text).weekday()]} {clock}":
                matches.append(slot)
        if len(matches) != 1:
            raise ValueError(f"'{column}'의 날짜와 시간이 확인되지 않아요. 현재 입력 양식을 내려받아 주세요.")
        slot_by_header[column] = matches[0]
    if len(set(slot_by_header.values())) != len(columns):
        raise ValueError("같은 날짜와 시간을 가리키는 열이 여러 개 있어요.")
    names = table["멤버"].str.strip()
    unknown = sorted(set(names) - set(members))
    if unknown:
        raise ValueError("등록되지 않은 멤버가 있어요. " + ", ".join(x or "(빈칸)" for x in unknown))
    if names.duplicated().any():
        raise ValueError("멤버는 CSV에 한 행씩만 적어 주세요.")
    responses = {}
    for name, row in zip(names, table.to_dict("records")):
        for column, slot in slot_by_header.items():
            value = row[column].strip()
            if value and value not in STATUS_OPTIONS:
                raise ValueError(f"{name}의 {column}에는 가능, 불가, 미응답 중 하나를 적어 주세요.")
            responses[(name, slot)] = value
    return responses


def init_state():
    """30일 기간과 빈 입력표를 열고 화면 조작 후에도 입력값을 유지합니다."""
    today = datetime.now(timezone(timedelta(hours=9))).date()
    initial_period = (today, today + timedelta(days=29))
    defaults = {
        "song_rows": pd.DataFrame(
            [[None] * len(SONG_COLUMNS)], columns=SONG_COLUMNS,
        ).astype({"목표 횟수": "Int64", "최소 인원": "Int64", "부분 연습 허용": "boolean"}),
        "initial_period": initial_period,
        "period": initial_period,
        "review_days": [],
        "review_slots": [],
        "responses": {},
        "song_revision": 0,
        "confirmed": None,
        "fixed_slots": [],
        "comparison_edits": {},
        "comparison_preview": None,
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def change_period():
    state = st.session_state
    selected = state.practice_dates
    if len(selected) != 2 or tuple(selected) == state.period:
        return
    state.period = tuple(selected)
    start, end = state.period
    state.review_days = [day for day in state.get("review_days", []) if start <= day <= end]
    state.fixed_slots = []
    state.comparison_edits = {}
    state.comparison_preview = None


def show_grid(key, *, label, corner, columns, rows, values, mark, on_edit):
    selectable = {cell["id"] for row in rows for cell in row["cells"] if cell}
    allowed_values = {"", "선택"} if mark == "toggle" else {"", "가능", "불가"}

    def apply_edits():
        component_state = st.session_state.get(key, {})
        selection = component_state.get("selection")
        if not isinstance(selection, dict):
            return
        changes = {}
        for cell_id in selectable:
            value = selection.get(cell_id, "")
            if isinstance(value, str) and value in allowed_values and value != values.get(cell_id, ""):
                changes[cell_id] = value
        if changes:
            on_edit(changes)

    REHEARSAL_GRID(
        key=key,
        data={
            "label": label,
            "corner": corner,
            "columns": columns,
            "rows": rows,
            "values": values,
            "mark": mark,
            "emptyLabel": "미선택" if mark == "toggle" else "미응답",
        },
        on_selection_change=apply_edits,
    )


def date_grid_rows(start, end):
    """기간에 포함되는 날짜를 월요일에서 일요일까지 일곱 열로 표시합니다."""
    first_week = start - timedelta(days=start.weekday())
    rows = []
    for offset in range(0, (end - first_week).days + 1, 7):
        monday = first_week + timedelta(days=offset)
        cells = []
        for day_offset in range(7):
            day = monday + timedelta(days=day_offset)
            if start <= day <= end:
                cell = {"id": day.isoformat(), "label": day_label(day), "text": f"{day:%m/%d}"}
            else:
                cell = None
            cells.append(cell)
        rows.append({"label": f"{monday:%m/%d}", "cells": cells})
    return rows


def show_time_grid(key, *, label, days, hours, slots, values, mark, on_edit):
    allowed = set(slots)
    rows = []
    for clock in hours:
        cells = []
        for day in days:
            slot = f"{day.isoformat()} {clock}"
            cells.append({"id": slot, "label": slot_label(slot)} if slot in allowed else None)
        rows.append({"label": clock, "cells": cells})
    show_grid(
        key, label=label, corner="시작 시간", columns=[day_label(day) for day in days],
        rows=rows, values=values, mark=mark, on_edit=on_edit,
    )


def updated_selection(selection, edits):
    selected = set(selection)
    for value, mark in edits.items():
        if mark:
            selected.add(value)
        else:
            selected.discard(value)
    return sorted(selected)


def edit_period():
    state = st.session_state
    st.subheader("연습 기간과 검토할 시간")
    selected = st.date_input(
        "연습 기간", value=state.initial_period, key="practice_dates", on_change=change_period,
        help="한 달에서 두 달 정도를 기준으로 시작일과 종료일을 고르세요.",
    )
    if len(selected) != 2:
        st.info("종료일을 선택하면 검토할 날짜를 다시 고를 수 있어요.")

    start, end = state.period
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    st.markdown("**검토할 날짜**")
    st.caption("달력에서 날짜를 클릭하거나 여러 날짜를 드래그하세요. 색칠된 칸에서 시작하면 선택을 해제해요.")

    def select_dates(dates):
        state.review_days = sorted(dates)

    def edit_dates(edits):
        existing = [day.isoformat() for day in state.review_days]
        select_dates([date.fromisoformat(day) for day in updated_selection(existing, edits)])

    select, clear, count = st.columns([1, 1, 2])
    select.button("날짜 전체 선택", on_click=select_dates, args=(days,))
    clear.button("날짜 전체 해제", on_click=select_dates, args=([],))
    count.caption(f"선택한 날짜 {len(state.review_days)}일")
    show_grid(
        "review_dates_grid", label="검토할 날짜", corner="주 시작", columns=list(DAYS),
        rows=date_grid_rows(start, end),
        values={day.isoformat(): "선택" for day in state.review_days},
        mark="toggle", on_edit=edit_dates,
    )

    bounds = START_TIMES + ["24:00"]
    earliest, latest = st.select_slider(
        "공통 검토 시간 범위", options=bounds, value=("00:00", "24:00"),
        key="review_hour_range", disabled=not state.review_days,
        help="시작 시각과 종료 시각을 정하면 선택한 모든 날짜에 같은 범위를 적용해요.",
    )
    hours = bounds[bounds.index(earliest):bounds.index(latest)]
    options = [
        f"{day.isoformat()} {clock}" for day in state.review_days for clock in hours
    ]
    state.review_slots = sorted(set(state.review_slots).intersection(options))
    st.markdown("**날짜별 후보 시간**")
    if not options:
        st.caption("날짜를 고르고 공통 시간 범위를 한 시간 이상으로 설정하세요.")
        return state.period, []

    def select_times(times):
        state.review_slots = sorted(times)

    def edit_times(edits):
        select_times(updated_selection(state.review_slots, edits))

    select, clear, count = st.columns([1, 1, 2])
    select.button("표시된 시간 전체 선택", on_click=select_times, args=(options,))
    clear.button("시간 전체 해제", on_click=select_times, args=([],))
    count.caption(f"선택한 후보 시간 {len(state.review_slots)}개")
    st.caption("날짜는 가로, 시간은 세로로 표시돼요. 필요한 칸을 클릭하거나 드래그하고, 날짜가 많으면 가로로 스크롤하세요.")
    show_time_grid(
        "review_times_grid", label="날짜별 후보 시간", days=state.review_days, hours=hours,
        slots=options, values={slot: "선택" for slot in state.review_slots},
        mark="toggle", on_edit=edit_times,
    )
    return state.period, state.review_slots


def availability_table(members, slots, responses):
    return pd.DataFrame({
        "멤버": members,
        **{slot: [responses.get((member, slot), "") for member in members] for slot in slots},
    })


def edit_inputs():
    state = st.session_state
    period, slots = edit_period()
    st.subheader("곡과 연습 조건")
    st.caption("회색 줄은 입력 예시예요. 아래 표에 실제 값을 입력하고, + 버튼으로 곡을 추가하세요.")
    st.html("""
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));
                gap:.45rem;padding:.5rem .7rem;border-radius:7px;
                background:var(--st-secondary-background-color,#f3f5f7);color:var(--st-faded-text-color,#697587);
                font-size:.85rem">
        <span>곡 · ex) 추추</span>
        <span>멤버 · ex) 김유림, 이지우</span>
        <span>목표 횟수 · ex) 3회</span>
        <span>부분 연습 허용 · ex) 체크</span>
        <span>최소 인원 · ex) 2명</span>
    </div>
    """)
    with st.form("songs"):
        edited_songs = st.data_editor(
            state.song_rows, num_rows="dynamic", hide_index=True,
            column_config={
                "곡": st.column_config.TextColumn("곡"),
                "멤버": st.column_config.TextColumn("멤버", width="medium"),
                "목표 횟수": st.column_config.NumberColumn(min_value=1, step=1, default=1),
                "부분 연습 허용": st.column_config.CheckboxColumn(default=False),
                "최소 인원": st.column_config.NumberColumn(min_value=1, step=1, default=1),
            },
            key=f"songs_{state.song_revision}",
        )
        st.caption(
            "멤버 이름은 쉼표로 구분하세요. 목표 횟수는 기간 전체 기준이며 빈칸이면 1회예요. "
            "최소 인원은 부분 연습을 허용할 때 사용해요."
        )
        if st.form_submit_button("곡 정보 적용"):
            try:
                read_songs(edited_songs)
            except ValueError as error:
                st.error(str(error))
            else:
                state.song_rows = edited_songs.reset_index(drop=True)
                state.song_revision += 1
                st.rerun()

    songs = read_songs(state.song_rows)
    st.subheader("멤버별 가능 시간")
    if not songs or not slots:
        st.info("위에서 검토할 시간을 고르고 곡 정보를 적용하면 응답 표가 열려요.")
        return period, songs, slots

    members = list(dict.fromkeys(member for song in songs.values() for member in song["members"]))
    availability = availability_table(members, slots, state.responses)
    member = st.selectbox("응답을 입력할 멤버", members, key="availability_member")
    mode = st.radio(
        "입력할 응답", ["가능", "불가", "지우기"], horizontal=True, key="availability_mode",
    )
    st.caption(
        "클릭하거나 여러 칸을 드래그하면 바로 반영돼요. "
        "초록은 가능, 빨강은 불가, 빈칸은 미응답이에요. 회색 칸은 후보 시간이 아니에요."
    )

    def edit_member(edits):
        for slot, value in edits.items():
            state.responses[(member, slot)] = value

    responses_by_slot = {
        slot: state.responses[(member, slot)]
        for slot in slots if state.responses.get((member, slot)) in ("가능", "불가")
    }
    show_time_grid(
        f"member_grid_{member}", label=f"{member}의 가능 시간",
        days=sorted({date.fromisoformat(slot[:10]) for slot in slots}),
        hours=sorted({slot[11:] for slot in slots}), slots=slots, values=responses_by_slot,
        mark="" if mode == "지우기" else mode, on_edit=edit_member,
    )

    with st.expander("가능 시간 CSV로 입력하기"):
        st.caption("양식에는 가능, 불가, 미응답을 적을 수 있어요. 빈칸은 미응답으로 저장됩니다.")
        st.download_button("현재 입력표 내려받기", availability.to_csv(index=False).encode("utf-8-sig"),
                           "가능시간_양식.csv", mime="text/csv")
        uploaded = st.file_uploader("가능 시간 CSV", type="csv")
        if st.button("CSV 적용", disabled=uploaded is None):
            try:
                responses = read_availability(uploaded.getvalue(), members, slots)
            except ValueError as error:
                st.error(f"CSV를 불러올 수 없어요. {error}")
            else:
                state.responses.update(responses)
                st.rerun()
    return period, songs, slots


def show_reasons(songs, slots, candidates, schedule, totals):
    missing_goals = totals.loc[totals["남은 목표"] > 0]
    if missing_goals.empty:
        st.success("모든 곡이 목표 횟수를 채웠어요.")
    for name, summary in missing_goals.iterrows():
        reasons = []
        competing = []
        eligible = 0
        for slot in slots:
            option = candidates[name][slot]
            if option["reasons"]:
                reasons.extend(option["reasons"])
            else:
                eligible += 1
                if slot in schedule and schedule[slot] != name:
                    competing.append(f"{slot_label(slot)} {schedule[slot]}")
        details = [f'배정 가능한 후보 {eligible}시간 중 {summary["배정"]}시간을 배정했어요.']
        if competing:
            details.append("다른 곡이 배정된 후보 시간 · " + ", ".join(competing))
        st.markdown(f'**{name} · {summary["남은 목표"]}회 부족**')
        for detail in details:
            st.write(detail)
        if reasons:
            reason_text = escape(", ".join(dict.fromkeys(reasons)))
            st.html(f'<strong style="color: #c33444">{reason_text}</strong>')

    with st.expander("곡별 후보 시간과 응답 확인"):
        name = st.selectbox("곡을 선택해 주세요", list(songs), key="inspect_song")
        rows = []
        for slot in slots:
            option = candidates[name][slot]
            if option["reasons"]:
                status = ", ".join(option["reasons"])
            else:
                kind = "전원 연습 가능" if option["full"] else "부분 연습 가능"
                owner = schedule.get(slot)
                status = f"{kind} · 배정 {owner}" if owner else kind
            rows.append([
                slot_label(slot), status, f'{len(option["present"])}/{option["total"]}명',
                ", ".join(option["absent"]) or "—", ", ".join(option["missing"]) or "—",
            ])
        st.dataframe(pd.DataFrame(rows, columns=["시간", "편성 조건", "참석 가능", "불가", "미응답"]),
                     hide_index=True)


def set_comparison_preview(strategy, slot, song):
    st.session_state.comparison_preview = (strategy, slot, song)


def cancel_comparison_preview():
    st.session_state.comparison_preview = None


def accept_comparison_preview(strategy, edits):
    state = st.session_state
    state.comparison_edits = {**state.comparison_edits, strategy: edits.copy()}
    cancel_comparison_preview()


def clear_comparison_edits(strategy):
    state = st.session_state
    state.comparison_edits = {
        label: edits for label, edits in state.comparison_edits.items() if label != strategy
    }
    cancel_comparison_preview()


def edited_plan(songs, slots, candidates, fixed, strategy, edits):
    for slot, name in edits.items():
        if slot in fixed and fixed[slot] != name:
            raise ValueError(f"{slot_label(slot)}에는 이미 공지한 {fixed[slot]} 일정이 고정돼 있어요.")
    return best_schedules(songs, slots, candidates, {**fixed, **edits})[strategy]


def compare_plans(songs, slots, candidates, fixed):
    if (not slots or not songs) and not fixed:
        st.info("입력 탭에서 시간과 곡을 등록하고 멤버별 가능 시간을 적용해 주세요.")
        return None
    try:
        plans = best_schedules(songs, slots, candidates, fixed)
    except ValueError as error:
        st.error(str(error))
        st.caption("입력 조건을 조정하거나 확정 시간표 탭에서 해당 고정을 해제해 주세요.")
        return None

    # 확인한 변경만 확정 탭에 보냅니다. 미리보기는 별도 안으로 계산합니다.
    state = st.session_state
    approved_plans = plans.copy()
    invalid_edits = {}
    for plan, edits in state.comparison_edits.items():
        try:
            approved_plans[plan] = edited_plan(songs, slots, candidates, fixed, plan, edits)
        except ValueError as error:
            invalid_edits[plan] = str(error)

    st.subheader("두 가지 편성안")
    st.caption("곡별 목표 횟수까지 배정해요. 선택한 기준의 결과가 같으면 다른 기준, 전체 연습 횟수, 참석률 순으로 비교합니다.")

    with st.container(border=True):
        st.subheader("자세히 볼 편성안")
        strategy = st.radio(
            "자세히 볼 편성안", STRATEGIES, horizontal=True, label_visibility="collapsed",
            format_func=lambda plan: f"**{plan}**",
        )
        st.caption(
            "선택한 기준의 상세 결과를 아래에서 볼 수 있어요. "
            "한 칸 바꾸기는 여기서 ‘변경 확인’을 누르면 ‘확정 시간표’ 탭에 반영돼요."
        )

    proposal = approved_plans[strategy]
    if strategy in invalid_edits:
        st.warning(f"입력 조건이 달라져 확인한 변경을 적용할 수 없어요. {invalid_edits[strategy]}")
        st.button("이 편성안의 이전 변경 지우기", on_click=clear_comparison_edits, args=(strategy,))
    display_plans = approved_plans.copy()
    preview = state.comparison_preview
    alternative = None
    if preview is not None and preview[0] == strategy:
        _, slot, song = preview
        trial_edits = {**state.comparison_edits.get(strategy, {}), slot: song}
        try:
            alternative = edited_plan(songs, slots, candidates, fixed, strategy, trial_edits)
        except ValueError as error:
            st.warning(str(error))
            st.button("미리보기 취소", on_click=cancel_comparison_preview)
        else:
            display_plans[strategy] = alternative

    totals_by_plan = {}
    for plan, schedule in display_plans.items():
        totals_by_plan[plan] = song_totals(songs, schedule, candidates)
    if alternative is not None:
        baseline_totals = song_totals(songs, proposal, candidates)
        preview_totals = totals_by_plan[strategy]
        st.html("""
        <style>
        .st-key-comparison_preview_controls,
        .st-key-comparison_preview_table,
        .st-key-comparison_preview_details {
            background-color: rgba(122, 132, 142, .12);
            border-radius: .55rem;
        }
        .st-key-comparison_preview_table [data-testid="stDataFrame"],
        .st-key-comparison_preview_details [data-testid="stDataFrame"] {
            opacity: .89;
        }
        </style>
        """)
        with st.container(border=True, key="comparison_preview_controls"):
            st.markdown(f"**변경 미리보기 · {slot_label(slot)}에 {escape(song)} 배정**")
            st.caption(
                f'전원 연습 {baseline_totals["전원 연습"].sum()}회 → {preview_totals["전원 연습"].sum()}회'
                f' · 한 번 이상 배정 {(baseline_totals["배정"] > 0).sum()}곡 → {(preview_totals["배정"] > 0).sum()}곡'
            )
            st.caption("‘변경 확인’을 누르면 이 안을 ‘확정 시간표’ 탭에서 볼 수 있어요.")
            accept, cancel = st.columns(2)
            accept.button(
                "변경 확인", type="primary", on_click=accept_comparison_preview,
                args=(strategy, trial_edits),
            )
            cancel.button("미리보기 취소", on_click=cancel_comparison_preview)
    elif state.comparison_edits.get(strategy) and strategy not in invalid_edits:
        st.caption("확인한 변경을 반영한 시간표예요. ‘확정 시간표’ 탭에서도 이 안을 볼 수 있어요.")

    for column, plan in zip(st.columns(2), STRATEGIES):
        is_preview = alternative is not None and plan == strategy
        card_key = "comparison_preview_table" if is_preview else None
        with column.container(border=is_preview, key=card_key):
            st.markdown(f"**{plan} · 미리보기**" if is_preview else f"**{plan}**")
            if plan == FULL_FIRST:
                st.caption("전원이 참석할 수 있는 연습을 최대한 많이 배정해요.")
            else:
                st.caption("가능한 많은 곡에 한 번 이상 연습을 배정해요. 부분 연습도 포함돼요.")
            table = totals_by_plan[plan]
            st.caption(f'전원 연습 {table["전원 연습"].sum()}회 · 1회 이상 편성 {(table["배정"] > 0).sum()}/{len(songs)}곡')
            if display_plans[plan]:
                st.dataframe(schedule_table(display_plans[plan], candidates, fixed), hide_index=True)
            else:
                st.info("현재 입력으로 배정할 수 있는 연습이 없어요.")

    totals = totals_by_plan[strategy]
    details_key = "comparison_preview_details" if alternative is not None else None
    with st.container(border=alternative is not None, key=details_key):
        st.subheader("곡별 목표와 배정 결과")
        st.dataframe(totals.reset_index(), hide_index=True)
        show_reasons(songs, slots, candidates, display_plans[strategy], totals)

    with st.expander("배정 한 칸을 바꿔 보기", expanded=preview is not None and preview[0] == strategy):
        possible = {
            slot: [name for name in songs
                   if not candidates[name][slot]["reasons"] and name != proposal.get(slot)]
            for slot in slots if slot not in fixed
        }
        available_slots = [slot for slot in possible if possible[slot]]
        if not available_slots:
            st.caption("고정되지 않은 시간에 배정할 수 있는 다른 곡이 없어요.")
        else:
            slot = st.selectbox(
                "바꿀 시간", [None] + available_slots, key="what_if_slot",
                format_func=lambda value: slot_label(value) if value else "시간 선택",
            )
            if slot is not None:
                name = st.selectbox("이 시간에 배정할 곡", possible[slot], key="what_if_song")
                st.button(
                    "위 표에 미리 적용", on_click=set_comparison_preview,
                    args=(strategy, slot, name),
                )
        if alternative is not None:
            st.caption("위의 회색 비교표에서 결과를 보고 ‘변경 확인’ 또는 ‘미리보기 취소’를 눌러 주세요.")
            st.markdown("**이 선택으로 달라지는 배정**")
            show_changes(proposal, alternative)
            changed_counts = pd.DataFrame({
                "기존 배정": baseline_totals["배정"], "변경 후 배정": totals["배정"],
            })
            changed_counts = changed_counts[changed_counts["기존 배정"] != changed_counts["변경 후 배정"]]
            if not changed_counts.empty:
                st.dataframe(changed_counts.reset_index(), hide_index=True)
    return None if strategy in invalid_edits else proposal


def confirm_schedule(proposal, period):
    state = st.session_state
    before = state.confirmed
    same_period = before is not None and before.get("period") == period
    old = before["schedule"] if same_period else {}
    state.fixed_slots = [
        slot for slot in state.fixed_slots if slot in old and old[slot] == proposal.get(slot)
    ]
    state.confirmed = {"period": period, "schedule": proposal, "before": old, "has_before": same_period}


def final_schedule(period, proposal, candidates):
    state = st.session_state
    st.subheader("시간표 확정과 공지")
    current = state.confirmed
    has_saved = current is not None and current.get("period") == period
    saved = current["schedule"] if has_saved else {}
    if proposal is not None and (proposal or saved):
        st.caption("편성안 비교 탭에서 선택한 결과를 확인하고 확정해 주세요.")
        if proposal:
            st.dataframe(schedule_table(proposal, candidates, state.fixed_slots), hide_index=True)
        else:
            st.info("현재 조건으로 배정할 수 있는 연습이 없어요.")
        if saved:
            with st.expander("현재 확정본과 비교"):
                show_changes(saved, proposal)
        st.button("이 편성안 확정", type="primary", on_click=confirm_schedule, args=(proposal, period))
    else:
        st.info("확정할 수 있는 편성안이 생기면 여기에 표시돼요.")

    if not has_saved:
        return
    st.subheader("선택 기간의 확정 시간표")
    if saved:
        st.multiselect(
            "이미 공지해 고정할 연습", list(saved), key="fixed_slots",
            format_func=lambda slot: f"{slot_label(slot)} · {saved[slot]}",
            help="이 시간의 곡 배정은 이후 편성안에도 유지돼요.",
        )
    else:
        st.info("선택 기간에 예정된 연습은 없어요.")
    table = schedule_table(saved, candidates, state.fixed_slots)
    if saved:
        st.dataframe(table, hide_index=True)
    if current["has_before"]:
        with st.expander("직전 확정본에서 변경된 시간대"):
            show_changes(current["before"], saved)

    has_conflict = (table["연습 유형"] == "재확인 필요").any()
    if has_conflict:
        st.warning("입력 조건이 바뀐 일정이 있어요. 다시 편성하고 확정하면 공지할 수 있어요.")
    else:
        start, end = period
        lines = [f'{start:%Y.%m.%d} ~ {end:%Y.%m.%d} 연습 시간표']
        entries = [
            f'{row["시간"]} | {row["곡"]} | {row["연습 유형"]} ({row["참석 인원"]})'
            for row in table.to_dict("records")
        ]
        lines += entries or ["선택 기간에 예정된 연습은 없습니다."]
        st.caption("아래 텍스트를 복사해 단체 채팅방에 올릴 수 있어요.")
        st.code("\n".join(lines), language=None)
        st.download_button("확정 시간표 CSV 내려받기", table.to_csv(index=False).encode("utf-8-sig"),
                           f"연습시간표_{start:%Y%m%d}_{end:%Y%m%d}.csv", mime="text/csv")


def main():
    st.set_page_config(page_title=TITLE, page_icon="🗓️", layout="wide")
    st.title(TITLE)
    if REHEARSAL_GRID is None:
        st.error("드래그 시간표를 열려면 Streamlit 1.52 이상으로 업데이트하세요.")
        st.code('python -m pip install "streamlit>=1.52" pandas', language="bash")
        return
    init_state()
    st.write("연습 기간과 곡별 멤버의 가능 시간을 입력하고 두 편성안을 비교하세요.")
    with st.expander("사용 방법"):
        st.markdown(
            "1. **연습 조건 입력**에서 날짜와 공통 시간 범위를 정해요. 곡을 등록하고 멤버별 시간표에서 가능 시간을 드래그해 입력해요.\n"
            "2. **편성안 비교**에서 전원 연습 우선과 여러 곡 연습 우선의 결과를 확인해요.\n"
            "3. **확정 시간표**에서 편성안을 확정하고 공지 문구를 복사하거나 CSV로 받아요."
        )
    inputs, comparison, final = st.tabs(["연습 조건 입력", "편성안 비교", "확정 시간표"])
    with inputs:
        period, songs, slots = edit_inputs()
    state = st.session_state
    candidates = candidate_times(songs, slots, state.responses)
    confirmed = state.confirmed
    same_period = confirmed is not None and confirmed.get("period") == period
    saved = confirmed["schedule"] if same_period else {}
    fixed = {slot: saved[slot] for slot in state.fixed_slots if slot in saved}
    with comparison:
        proposal = compare_plans(songs, slots, candidates, fixed)
    with final:
        final_schedule(period, proposal, candidates)


if __name__ == "__main__":
    main()
