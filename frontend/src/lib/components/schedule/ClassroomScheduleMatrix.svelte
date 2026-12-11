<script lang="ts">
  import { onMount } from "svelte";
  import { page } from "$app/state";
  import { goto } from "$app/navigation";
  import { 
    Search, 
    Filter, 
    Check, 
    Download, 
    Building2, 
    AlertTriangle, 
    Clock, 
    DoorOpen, 
    CheckCircle2,
    Calendar,
    X,
    Sparkles
  } from "lucide-svelte";
  import { API_BASE } from "$lib/config";
  import { fetchJsonCached } from "$lib/cache";
  import {
    compareLocaleTr,
    compileFoldedQuery,
    exportToCSV,
    matchRequestedTerm,
    matchesFoldedFields,
    selectDefaultTerm
  } from "$lib/utils";
  import { resolveRoomLocation } from "$lib/campus";
  import { normalizeSessionKind, SESSION_KIND_META } from "$lib/slots";
  import type { Term, GhostScheduleItem, FacetDistribution } from "$lib/types";

  let terms = $state<Term[]>([]);
  let globalFacets = $state<FacetDistribution>({});
  let selectedTerm = $state("");
  let selectedCampuses = $state<string[]>([]); // empty array means All Campuses
  let selectedBuilding = $state("");
  let selectedHour = $state<number | null>(null); // null means All Hours
  let availabilityFilter = $state<"all" | "occupied" | "free" | "conflicts">("all");
  let roomSearch = $state("");
  let selectedDepts = $state<string[]>([]);
  let deptSearch = $state("");
  let isDeptOpen = $state(false);
  let deptDropdownContainer = $state<HTMLDivElement | null>(null);
  let scheduleData = $state<GhostScheduleItem[]>([]);
  let loading = $state(false);
  let scheduleError = $state<string | null>(null);
  let scheduleAbortController: AbortController | null = null;

  $effect(() => {
    if (!isDeptOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        isDeptOpen = false;
      }
    };
    const onPointerDown = (e: PointerEvent) => {
      if (deptDropdownContainer && !deptDropdownContainer.contains(e.target as Node)) {
        isDeptOpen = false;
      }
    };
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("pointerdown", onPointerDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("pointerdown", onPointerDown);
    };
  });

  const days = ["M", "T", "W", "Th", "F", "St", "Su"];
  const dayLabels: Record<string, string> = {
    M: "Monday",
    T: "Tuesday",
    W: "Wednesday",
    Th: "Thursday",
    F: "Friday",
    St: "Saturday",
    Su: "Sunday"
  };

  const hours = Array.from({ length: 14 }, (_, i) => i + 1);
  const CAMPUS_ORDER = ["Güney", "Kuzey", "Hisar", "Uçaksavar", "Kandilli", "Kilyos", "Virtual", "Other"];
  const CAMPUS_DISPLAY_LABELS: Record<string, string> = {
    "Güney": "🏛️ Güney Kampüs (South)",
    "Kuzey": "🏫 Kuzey Kampüs (North)",
    "Hisar": "🏰 Hisar Kampüs",
    "Uçaksavar": "🏃 Uçaksavar Kampüs",
    "Kandilli": "🔭 Kandilli Kampüs",
    "Kilyos": "🌊 Sarıtepe Kampüs (Kilyos)",
    "Virtual": "💻 Virtual / Remote"
  };

  interface BuildingGroup {
    building: string;
    campus: string;
    rooms: string[];
  }

  interface CampusGroup {
    campus: string;
    buildings: BuildingGroup[];
    totalRooms: number;
  }

  function compareCampusOrder(a: string, b: string): number {
    const idxA = CAMPUS_ORDER.indexOf(a);
    const idxB = CAMPUS_ORDER.indexOf(b);
    if (idxA !== -1 && idxB !== -1) return idxA - idxB;
    if (idxA !== -1) return -1;
    if (idxB !== -1) return 1;
    return compareLocaleTr(a, b);
  }

  function normalizeCampusName(campus?: string): string {
    return !campus || campus === "Campus" ? "Other" : campus;
  }

  function matchesAvailability(
    room: string,
    mode: "all" | "occupied" | "free" | "conflicts",
    focusHour: number | null,
    conflicts: Set<string>,
    slotsByRoomHour: Map<string, GhostScheduleItem[]>
  ): boolean {
    if (mode === "all") return true;
    if (mode === "conflicts") {
      return focusHour !== null
        ? (slotsByRoomHour.get(`${room}|${focusHour}`)?.length ?? 0) > 1
        : conflicts.has(room);
    }
    const wantOccupied = mode === "occupied";
    const checkHours = focusHour !== null ? [focusHour] : hours;
    return checkHours.some((h) => {
      const hasSlots = (slotsByRoomHour.get(`${room}|${h}`)?.length ?? 0) > 0;
      return wantOccupied ? hasSlots : !hasSlots;
    });
  }

  // Active Day
  let activeDay = $state("M");
  let filteredSchedule = $derived(scheduleData.filter(s => s.day_code === activeDay));

  // Multi-slot collision mapping: key = "room_name|slot_hour" -> GhostScheduleItem[]
  let slotMap = $derived.by(() => {
    const map = new Map<string, GhostScheduleItem[]>();
    for (const s of filteredSchedule) {
      const key = `${s.room_name}|${s.slot_hour}`;
      const list = map.get(key);
      if (list) list.push(s);
      else map.set(key, [s]);
    }
    return map;
  });

  // Room to Location (Building & Campus) mapping
  let roomLocationMap = $derived.by(() => {
    const map = new Map<string, { building: string; campus: string }>();
    for (const s of scheduleData) {
      if (map.has(s.room_name)) continue;
      const loc = resolveRoomLocation(s.room_name, s.building);
      const resolvedCampus = normalizeCampusName(loc.campus);
      map.set(s.room_name, {
        building: s.building || loc.building,
        campus: s.campus && s.campus !== "Campus" ? s.campus : resolvedCampus
      });
    }
    return map;
  });

  // Conflict metrics for the active day
  let conflictEntries = $derived(
    Array.from(slotMap.entries()).filter(([_, slots]) => slots.length > 1)
  );
  let conflictCount = $derived(conflictEntries.length);
  let conflictRoomNames = $derived(new Set(conflictEntries.map(([key]) => key.split("|")[0])));

  // Available unique campuses with room counts
  let availableCampuses = $derived.by(() => {
    const cMap = new Map<string, Set<string>>();
    for (const s of scheduleData) {
      const loc = roomLocationMap.get(s.room_name) || resolveRoomLocation(s.room_name, s.building);
      const cName = normalizeCampusName(loc.campus);
      if (!cMap.has(cName)) cMap.set(cName, new Set());
      cMap.get(cName)!.add(s.room_name);
    }
    return Array.from(cMap.entries())
      .map(([name, set]) => ({ name, count: set.size }))
      .sort((a, b) => compareCampusOrder(a.name, b.name));
  });

  // Available unique buildings (filtered by selectedCampuses if active)
  let availableBuildings = $derived.by(() => {
    const bCountMap = new Map<string, Set<string>>();
    for (const s of scheduleData) {
      const loc = roomLocationMap.get(s.room_name) || resolveRoomLocation(s.room_name, s.building);
      const cName = normalizeCampusName(loc.campus);
      if (selectedCampuses.length > 0 && !selectedCampuses.includes(cName)) continue;
      if (!bCountMap.has(loc.building)) bCountMap.set(loc.building, new Set());
      bCountMap.get(loc.building)!.add(s.room_name);
    }
    return Array.from(bCountMap.entries())
      .map(([name, roomSet]) => ({ name, count: roomSet.size }))
      .sort((a, b) => compareLocaleTr(a.name, b.name));
  });

  const compiledRoomQuery = $derived(compileFoldedQuery(roomSearch));
  const compiledDeptQuery = $derived(compileFoldedQuery(deptSearch));

  function roomMatchesQuery(room: string, building: string, tokens: readonly string[]): boolean {
    return matchesFoldedFields([room, room.replace(/\s+/g, ""), building], tokens);
  }

  function isRoomIncluded(room: string, building: string, cName: string): boolean {
    if (!roomMatchesQuery(room, building, compiledRoomQuery)) return false;
    if (selectedCampuses.length > 0 && !selectedCampuses.includes(cName)) return false;
    if (selectedBuilding && building !== selectedBuilding) return false;
    return matchesAvailability(room, availabilityFilter, selectedHour, conflictRoomNames, slotMap);
  }

  let buildingGroups = $derived.by(() => {
    const activeRooms =
      availabilityFilter === "all" || availabilityFilter === "free"
        ? Array.from(roomLocationMap.keys())
        : Array.from(new Set(filteredSchedule.map(s => s.room_name)));
    const bMap = new Map<string, { campus: string; rooms: string[] }>();

    for (const room of activeRooms) {
      const loc = roomLocationMap.get(room) || resolveRoomLocation(room);
      const cName = normalizeCampusName(loc.campus);
      if (!isRoomIncluded(room, loc.building, cName)) continue;

      if (!bMap.has(loc.building)) {
        bMap.set(loc.building, { campus: cName, rooms: [] });
      }
      bMap.get(loc.building)!.rooms.push(room);
    }

    return Array.from(bMap.entries())
      .map(([building, data]) => ({
        building,
        campus: data.campus,
        rooms: data.rooms.sort(compareLocaleTr)
      }))
      .sort((a, b) => compareLocaleTr(a.building, b.building));
  });

  // Hierarchical Campus -> Building groups for clean tabular presentation
  let campusGroups = $derived.by(() => {
    const cMap = new Map<string, BuildingGroup[]>();
    for (const bg of buildingGroups) {
      if (!cMap.has(bg.campus)) cMap.set(bg.campus, []);
      cMap.get(bg.campus)!.push(bg);
    }
    return Array.from(cMap.entries())
      .map(([campus, buildings]) => ({
        campus,
        buildings,
        totalRooms: buildings.reduce((sum, b) => sum + b.rooms.length, 0)
      }))
      .sort((a, b) => compareCampusOrder(a.campus, b.campus));
  });

  let totalVisibleRooms = $derived(buildingGroups.reduce((sum, g) => sum + g.rooms.length, 0));

  const sortedDepts = $derived(
    globalFacets.dept_code ? Object.keys(globalFacets.dept_code).sort(compareLocaleTr) : []
  );

  const filteredDepts = $derived(
    sortedDepts.filter((d) => matchesFoldedFields([d], compiledDeptQuery))
  );

  function toggleCampus(campusName: string) {
    if (campusName === "") {
      selectedCampuses = [];
    } else if (selectedCampuses.includes(campusName)) {
      selectedCampuses = selectedCampuses.filter(c => c !== campusName);
    } else {
      selectedCampuses = [...selectedCampuses, campusName];
    }
    selectedBuilding = "";
  }

  function isCampusActive(campusName: string): boolean {
    if (campusName === "") return selectedCampuses.length === 0;
    return selectedCampuses.includes(campusName);
  }

  function toggleDept(dept: string) {
    if (selectedDepts.includes(dept)) {
      selectedDepts = selectedDepts.filter(d => d !== dept);
    } else {
      selectedDepts = [...selectedDepts, dept];
    }
    fetchSchedule();
  }

  function resolveInitialTerm(availableTerms: Term[]): string {
    if (availableTerms.length === 0) return "";
    const fromUrl = matchRequestedTerm(availableTerms, page.url.searchParams.get("term"));
    if (fromUrl) return fromUrl;
    return selectDefaultTerm(availableTerms, "rooms");
  }

  function handleTermChange() {
    if (selectedTerm && typeof window !== "undefined") {
      const url = new URL(window.location.href);
      url.searchParams.set("term", selectedTerm);
      goto(url.toString(), { replaceState: true, noScroll: true, keepFocus: true });
    }
    fetchSchedule();
  }

  async function fetchInitialData() {
    scheduleError = null;
    try {
      const [termsData, facetsData] = await Promise.all([
        fetchJsonCached<Term[]>(`${API_BASE}/v1/terms`),
        fetchJsonCached<FacetDistribution>(`${API_BASE}/v1/facets`)
      ]);
      if (termsData) {
        terms = termsData;
      }
      if (facetsData) {
        globalFacets = facetsData;
      }
      
      if (terms.length > 0 && !selectedTerm) {
        selectedTerm = resolveInitialTerm(terms);
        fetchSchedule();
      }
    } catch (e) {
      console.error("Failed to load classroom schedule data", e);
      scheduleError = e instanceof Error ? e.message : "Failed to load academic terms and schedule metadata.";
    }
  }

  async function fetchSchedule() {
    if (!selectedTerm) return;
    if (scheduleAbortController) scheduleAbortController.abort();
    const controller = new AbortController();
    scheduleAbortController = controller;
    loading = true;
    scheduleError = null;
    try {
      const params = new URLSearchParams();
      selectedDepts.forEach(d => params.append("dept", d));
      // Load term schedule so campus selections toggle instantly in-memory without destructive loss
      const encodedTerm = selectedTerm.split("/").map(encodeURIComponent).join("/");
      const res = await fetch(`${API_BASE}/v1/analytics/ghost-schedule/${encodedTerm}?${params.toString()}`, {
        signal: controller.signal
      });
      if (scheduleAbortController !== controller) return;
      if (res.ok) {
        scheduleData = await res.json();
      } else {
        scheduleData = [];
        scheduleError = `Failed to load classroom schedule for ${selectedTerm} (HTTP ${res.status}).`;
      }
    } catch (e) {
      if (e instanceof Error && e.name === "AbortError") return;
      console.error("Failed to fetch classroom schedule", e);
      if (scheduleAbortController === controller) {
        scheduleData = [];
        scheduleError = e instanceof Error ? e.message : `Failed to load classroom schedule for ${selectedTerm}.`;
      }
    } finally {
      if (scheduleAbortController === controller && !controller.signal.aborted) {
        loading = false;
      }
    }
  }

  function handleExport() {
    if (scheduleData.length === 0) return;

    const fullWeekSlotMap = new Map<string, GhostScheduleItem[]>();
    for (const s of scheduleData) {
      const key = `${s.day_code}|${s.room_name}|${s.slot_hour}`;
      const list = fullWeekSlotMap.get(key);
      if (list) list.push(s);
      else fullWeekSlotMap.set(key, [s]);
    }
    
    const exportData = scheduleData.map(s => {
      const slots = fullWeekSlotMap.get(`${s.day_code}|${s.room_name}|${s.slot_hour}`);
      const isConflict = slots && slots.length > 1;
      const loc = roomLocationMap.get(s.room_name) || resolveRoomLocation(s.room_name, s.building);
      return {
        term: selectedTerm,
        campus: loc.campus,
        building: loc.building,
        room: s.room_name,
        day: s.day_code,
        hour: s.slot_hour,
        course_code: s.course_code,
        section: s.section || "",
        session_type: normalizeSessionKind(s.session_type, s.slot_title),
        department: s.dept_kisaadi,
        is_conflict: isConflict ? "YES" : "NO",
        simultaneous_courses: isConflict
          ? slots.map(c => `${c.course_code}${c.section ? `.${c.section}` : ""}`).join("; ")
          : ""
      };
    });
    
    exportToCSV(exportData, `boun_classroom_schedule_${selectedTerm.replace('/', '-')}_${new Date().toISOString().split('T')[0]}`);
  }

  function resetAllFilters() {
    selectedCampuses = [];
    selectedBuilding = "";
    selectedHour = null;
    availabilityFilter = "all";
    roomSearch = "";
    selectedDepts = [];
    fetchSchedule();
  }

  onMount(() => {
    fetchInitialData();
    return () => {
      scheduleAbortController?.abort();
    };
  });
</script>

<div class="space-y-4 sm:space-y-6">
  <!-- Top Control Bar: Term & Export -->
  <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
    <div>
      <h2 class="font-serif text-lg sm:text-xl font-bold text-[#002d72] dark:text-slate-50 tracking-tight flex items-center gap-2">
        <DoorOpen size={20} class="text-[#c5a059]" />
        All Classes & Classroom Timetable Matrix
      </h2>
      <p class="font-sans text-xs sm:text-sm text-[#525f7f] mt-0.5 dark:text-slate-400">
        Classroom physical allocation, occupancy heatmaps, empty study room discovery, and schedule collision audits.
      </p>
    </div>

    <button 
      onclick={handleExport}
      disabled={scheduleData.length === 0}
      class="flex items-center justify-center space-x-2 bg-white border border-[#e5e0d8] text-[#161e2e] px-4 py-2 rounded-lg text-xs font-semibold hover:bg-[#f3efe6] transition-colors shadow-2xs dark:bg-slate-800 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-700 disabled:opacity-40 cursor-pointer w-full sm:w-auto shrink-0"
    >
      <Download size={13} />
      <span>Export Matrix CSV</span>
    </button>
  </div>

  <!-- Primary Filter Controls -->
  <div class="bg-white p-4 sm:p-5 rounded-xl border border-[#e5e0d8] shadow-2xs dark:bg-[#121827] dark:border-[#1e293b] space-y-4">
    <!-- Top Row Selectors -->
    <div class="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-3">
      <!-- Term Selector -->
      <div class="flex flex-col space-y-1">
        <label for="matrix-term-select" class="font-mono text-[10px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider">Academic Term</label>
        <select 
          id="matrix-term-select"
          bind:value={selectedTerm} 
          onchange={handleTermChange}
          class="w-full p-2 bg-[#faf8f5] border border-[#e5e0d8] rounded-lg text-xs font-semibold text-[#161e2e] outline-hidden focus:ring-1 focus:ring-[#002d72] transition-colors dark:bg-[#0a0e1a] dark:border-[#1e293b] dark:text-slate-200 cursor-pointer font-mono"
        >
          {#each terms as term}
            <option value={term.id}>{term.id}{term.is_current ? " (Current)" : ""}</option>
          {/each}
        </select>
      </div>

      <!-- Campus Selector -->
      <div class="flex flex-col space-y-1">
        <label for="matrix-campus-select" class="font-mono text-[10px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider">Campus Filter</label>
        <select 
          id="matrix-campus-select"
          value={selectedCampuses.length === 1 ? selectedCampuses[0] : ""} 
          onchange={(e) => {
            const val = (e.target as HTMLSelectElement).value;
            selectedCampuses = val ? [val] : [];
            selectedBuilding = "";
          }}
          class="w-full p-2 bg-[#faf8f5] border border-[#e5e0d8] rounded-lg text-xs font-semibold text-[#161e2e] outline-hidden focus:ring-1 focus:ring-[#002d72] transition-colors dark:bg-[#0a0e1a] dark:border-[#1e293b] dark:text-slate-200 cursor-pointer font-mono"
        >
          <option value="">{selectedCampuses.length === 0 ? 'All Campuses' : `${selectedCampuses.length} Campuses Active`} ({availableCampuses.reduce((acc, c) => acc + c.count, 0)})</option>
          {#each availableCampuses as c}
            <option value={c.name}>{c.name} Kampüs ({c.count})</option>
          {/each}
        </select>
      </div>

      <!-- Building Selector -->
      <div class="flex flex-col space-y-1">
        <label for="matrix-building-select" class="font-mono text-[10px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider">Building Filter</label>
        <select 
          id="matrix-building-select"
          bind:value={selectedBuilding} 
          class="w-full p-2 bg-[#faf8f5] border border-[#e5e0d8] rounded-lg text-xs font-semibold text-[#161e2e] outline-hidden focus:ring-1 focus:ring-[#002d72] transition-colors dark:bg-[#0a0e1a] dark:border-[#1e293b] dark:text-slate-200 cursor-pointer font-mono"
        >
          <option value="">All Buildings ({availableBuildings.length})</option>
          {#each availableBuildings as b}
            <option value={b.name}>{b.name} ({b.count} {b.count === 1 ? "room" : "rooms"})</option>
          {/each}
        </select>
      </div>

      <!-- Department Multi-select -->
      <div class="flex flex-col space-y-1 relative">
        <span class="font-mono text-[10px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider">Department</span>
        <div class="relative" bind:this={deptDropdownContainer}>
          <button
            type="button"
            onclick={() => isDeptOpen = !isDeptOpen}
            aria-expanded={isDeptOpen}
            aria-haspopup="listbox"
            class="w-full flex items-center justify-between p-2 bg-[#faf8f5] border border-[#e5e0d8] rounded-lg text-xs font-semibold text-[#161e2e] outline-hidden hover:border-[#c5a059] transition-colors dark:bg-[#0a0e1a] dark:border-[#1e293b] dark:text-slate-200 cursor-pointer font-mono"
          >
            <span class="truncate">
              {selectedDepts.length === 0 ? 'All Departments' : `${selectedDepts.length} Selected`}
            </span>
            <Filter size={12} class="text-[#525f7f] ml-2 shrink-0" />
          </button>

          {#if isDeptOpen}
            <div class="absolute top-full right-0 sm:left-0 md:left-auto md:right-0 mt-2 w-72 max-w-[calc(100vw-2rem)] bg-white border border-[#e5e0d8] rounded-xl shadow-xl z-50 overflow-hidden dark:bg-[#121827] dark:border-[#1e293b]">
              <div class="p-2.5 border-b border-[#e5e0d8] bg-[#f3efe6]/60 dark:border-[#1e293b] dark:bg-[#0a0e1a]">
                <div class="relative">
                  <Search class="absolute left-2.5 top-1/2 -translate-y-1/2 text-[#525f7f]" size={12} />
                  <input 
                    type="text" 
                    bind:value={deptSearch}
                    placeholder="Search departments..."
                    class="w-full pl-8 pr-2 py-1.5 bg-[#faf8f5] border border-[#e5e0d8] rounded-md text-xs outline-hidden focus:ring-1 focus:ring-[#002d72] dark:bg-[#0a0e1a] dark:border-[#1e293b] dark:text-white"
                  />
                </div>
              </div>
              
              <div class="max-h-60 overflow-y-auto p-2 custom-scrollbar space-y-1">
                {#each filteredDepts as dept}
                  <button 
                    onclick={() => toggleDept(dept)}
                    class="w-full flex items-center justify-between p-1.5 rounded-md text-xs transition-colors cursor-pointer
                    {selectedDepts.includes(dept) 
                      ? 'bg-[#002d72]/10 text-[#002d72] font-semibold dark:bg-[#8cc8ea]/15 dark:text-[#8cc8ea]' 
                      : 'text-[#161e2e] dark:text-slate-300 hover:bg-[#f3efe6] dark:hover:bg-slate-800/60'}"
                  >
                    <div class="flex items-center space-x-2">
                      <div class="w-3.5 h-3.5 rounded border flex items-center justify-center
                        {selectedDepts.includes(dept) 
                          ? 'bg-[#002d72] border-[#002d72] dark:bg-[#8cc8ea] dark:border-[#8cc8ea]' 
                          : 'bg-white border-[#e5e0d8] dark:bg-[#0a0e1a] dark:border-slate-700'}">
                        {#if selectedDepts.includes(dept)}
                          <Check size={10} class="text-white dark:text-[#0a0e1a] stroke-[3]" />
                        {/if}
                      </div>
                      <span class="font-mono">{dept}</span>
                    </div>
                  </button>
                {/each}
              </div>

              {#if selectedDepts.length > 0}
                <div class="p-2 border-t border-[#e5e0d8] bg-[#f3efe6]/40 dark:border-[#1e293b] dark:bg-[#0a0e1a]">
                  <button 
                    onclick={() => { selectedDepts = []; isDeptOpen = false; fetchSchedule(); }}
                    class="w-full py-1.5 font-mono text-[10px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider hover:bg-[#e5e0d8] dark:hover:bg-slate-800 rounded transition-colors cursor-pointer"
                  >
                    Clear Selection
                  </button>
                </div>
              {/if}
            </div>
          {/if}
        </div>
      </div>
    </div>

    <!-- Campus Shortcut Pills (Multi-Select Non-Destructive Filter) -->
    <div class="flex flex-wrap items-center gap-1.5 pt-2 border-t border-[#e5e0d8]/60 dark:border-[#1e293b]/60">
      <span class="font-mono text-[10px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider mr-1">
        Campuses:
      </span>
      <button 
        type="button"
        onclick={() => toggleCampus("")}
        class="px-2.5 py-1 text-xs font-mono rounded-md border transition-all cursor-pointer {
          selectedCampuses.length === 0 
            ? 'bg-[#002d72] text-white border-[#002d72] shadow-2xs dark:bg-[#8cc8ea] dark:text-[#0a0e1a] font-bold' 
            : 'bg-[#faf8f5] text-[#525f7f] border-[#e5e0d8] hover:text-[#002d72] dark:bg-[#0a0e1a] dark:text-slate-400 dark:border-slate-800'
        }"
      >
        All Campuses
      </button>
      {#each availableCampuses as c}
        {@const active = isCampusActive(c.name)}
        <button 
          type="button"
          onclick={() => toggleCampus(c.name)}
          class="px-2.5 py-1 text-xs font-mono rounded-md border transition-all cursor-pointer flex items-center space-x-1 {
            active && selectedCampuses.length > 0
              ? 'bg-[#002d72] text-white border-[#002d72] shadow-2xs dark:bg-[#8cc8ea] dark:text-[#0a0e1a] font-bold' 
              : active && selectedCampuses.length === 0
                ? 'bg-[#002d72]/15 text-[#002d72] border-[#002d72]/30 dark:bg-[#8cc8ea]/20 dark:text-[#8cc8ea] dark:border-[#8cc8ea]/30 font-medium'
                : 'bg-[#faf8f5] text-[#525f7f] border-[#e5e0d8] hover:text-[#002d72] dark:bg-[#0a0e1a] dark:text-slate-400 dark:border-slate-800'
          }"
          title="Toggle {c.name} in view"
        >
          <span>{c.name}</span>
          <span class="opacity-75 text-[10px]">({c.count})</span>
        </button>
      {/each}
    </div>

    <!-- Schedule Availability & Search Filter Row -->
    <div class="grid grid-cols-1 md:grid-cols-12 gap-3 pt-2 border-t border-[#e5e0d8]/60 dark:border-[#1e293b]/60 items-center">
      <!-- Availability / Occupancy Mode Buttons -->
      <div class="md:col-span-6 flex flex-col space-y-1">
        <span class="font-mono text-[10px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider">
          Classroom Schedule Availability
        </span>
        <div class="flex flex-wrap sm:flex-nowrap items-center gap-1 bg-[#faf8f5] dark:bg-[#0a0e1a] p-1 rounded-lg border border-[#e5e0d8] dark:border-[#1e293b] font-mono text-xs">
          <button 
            type="button"
            onclick={() => availabilityFilter = "all"}
            class="flex-1 min-w-[56px] px-2 py-1 rounded text-center font-medium whitespace-nowrap transition-colors cursor-pointer {
              availabilityFilter === 'all' 
                ? 'bg-[#002d72] text-white dark:bg-[#8cc8ea] dark:text-[#0a0e1a] font-bold shadow-2xs' 
                : 'text-[#525f7f] dark:text-slate-400 hover:text-[#002d72]'
            }"
          >
            All
          </button>
          <button 
            type="button"
            onclick={() => availabilityFilter = "occupied"}
            class="flex-1 min-w-[68px] px-2 py-1 rounded text-center font-medium whitespace-nowrap transition-colors cursor-pointer {
              availabilityFilter === 'occupied' 
                ? 'bg-[#002d72] text-white dark:bg-[#8cc8ea] dark:text-[#0a0e1a] font-bold shadow-2xs' 
                : 'text-[#525f7f] dark:text-slate-400 hover:text-[#002d72]'
            }"
          >
            In-Use
          </button>
          <button 
            type="button"
            onclick={() => availabilityFilter = "free"}
            class="flex-1 min-w-[64px] px-2 py-1 rounded text-center font-medium whitespace-nowrap transition-colors cursor-pointer flex items-center justify-center gap-1 {
              availabilityFilter === 'free' 
                ? 'bg-emerald-600 text-white font-bold shadow-2xs' 
                : 'text-emerald-700 dark:text-emerald-400 hover:bg-emerald-500/10'
            }"
            title="Show available / empty classrooms for study sessions"
          >
            <Sparkles size={11} class="shrink-0" />
            <span>Free</span>
          </button>
          <button 
            type="button"
            onclick={() => availabilityFilter = "conflicts"}
            title="{conflictCount} room {conflictCount === 1 ? 'conflict' : 'conflicts'} on {dayLabels[activeDay]}"
            aria-label="Filter {conflictCount} room {conflictCount === 1 ? 'conflict' : 'conflicts'} on {dayLabels[activeDay]}"
            class="flex-auto sm:flex-none shrink-0 py-1 px-2.5 rounded text-center font-medium whitespace-nowrap transition-colors cursor-pointer flex items-center justify-center gap-1 text-[11px] {
              availabilityFilter === 'conflicts' 
                ? 'bg-amber-600 text-white font-bold shadow-2xs' 
                : 'text-amber-800 dark:text-amber-400 hover:bg-amber-500/10'
            }"
          >
            <AlertTriangle size={11} class="shrink-0" />
            <span class="whitespace-nowrap">Conflicts ({conflictCount})</span>
          </button>
        </div>
      </div>

      <!-- Specific Hour Filter -->
      <div class="md:col-span-3 flex flex-col space-y-1">
        <label for="matrix-slot-select" class="font-mono text-[10px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider">
          Filter Specific Slot Hour
        </label>
        <select 
          id="matrix-slot-select"
          bind:value={selectedHour}
          class="w-full p-2 bg-[#faf8f5] border border-[#e5e0d8] rounded-lg text-xs font-semibold text-[#161e2e] outline-hidden focus:ring-1 focus:ring-[#002d72] dark:bg-[#0a0e1a] dark:border-[#1e293b] dark:text-slate-200 cursor-pointer font-mono"
        >
          <option value={null}>All Hours (1–14)</option>
          {#each hours as h}
            <option value={h}>Slot {h} ({h + 8 < 10 ? '0' : ''}{h + 8}:00 - {h + 9 < 10 ? '0' : ''}{h + 9}:00)</option>
          {/each}
        </select>
      </div>

      <!-- Room Search Input -->
      <div class="md:col-span-3 flex flex-col space-y-1">
        <label for="room-search" class="font-mono text-[10px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider">
          Room Name Search
        </label>
        <div class="relative">
          <Search size={13} class="absolute left-2.5 top-1/2 -translate-y-1/2 text-[#8a94a6] dark:text-slate-500" />
          <input 
            id="room-search"
            type="text" 
            bind:value={roomSearch}
            placeholder="e.g. HH 108, NH 101, KB 201..."
            class="w-full pl-8 pr-3 py-1.5 text-xs bg-[#faf8f5] dark:bg-[#0a0e1a] border border-[#e5e0d8] dark:border-[#1e293b] rounded-lg text-[#161e2e] dark:text-slate-100 placeholder-[#8a94a6] focus:outline-hidden focus:ring-1 focus:ring-[#002d72] font-mono"
          />
        </div>
      </div>
    </div>

    <!-- Day Navigation Bar -->
    <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pt-3 border-t border-[#e5e0d8] dark:border-[#1e293b]">
      <div class="flex items-center space-x-2">
        <span class="font-mono text-[10px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider">Day:</span>
        <div class="flex bg-[#e5e0d8] p-1 rounded-lg border border-[#e5e0d8] dark:bg-[#0a0e1a] dark:border-[#1e293b] overflow-x-auto no-scrollbar font-mono">
          {#each days as day}
            <button 
              onclick={() => activeDay = day}
              class="px-3 sm:px-3.5 py-1 rounded text-xs font-semibold transition-colors shrink-0 cursor-pointer {
                activeDay === day 
                  ? 'bg-[#002d72] text-white dark:bg-[#8cc8ea] dark:text-[#0a0e1a] shadow-2xs font-bold' 
                  : 'text-[#525f7f] hover:text-[#002d72] dark:text-slate-400 dark:hover:text-slate-200'
              }"
            >
              {day}
            </button>
          {/each}
        </div>
        <span class="text-xs text-[#525f7f] dark:text-slate-400 hidden sm:inline">
          ({dayLabels[activeDay]})
        </span>
      </div>

      <!-- Legend -->
      <div class="flex items-center space-x-3 font-mono text-[10px] flex-wrap gap-y-1">
        <div class="flex items-center space-x-1.5">
          <div class="w-2.5 h-2.5 bg-[#002d72]/15 border border-[#002d72]/30 rounded dark:bg-[#8cc8ea]/20 dark:border-[#8cc8ea]/40"></div>
          <span class="text-[#525f7f] dark:text-slate-400 uppercase tracking-wider">Occupied</span>
        </div>
        <div class="flex items-center space-x-1.5">
          <div class="w-2.5 h-2.5 bg-amber-500/20 border border-amber-500/60 rounded dark:bg-amber-950/50 dark:border-amber-500"></div>
          <span class="text-amber-800 dark:text-amber-300 font-bold uppercase tracking-wider">Conflict</span>
        </div>
        <div class="flex items-center space-x-1.5">
          <div class="w-2.5 h-2.5 bg-[#faf8f5] border border-[#e5e0d8] rounded dark:bg-[#0a0e1a] dark:border-[#1e293b]"></div>
          <span class="text-[#525f7f] dark:text-slate-400 uppercase tracking-wider">Free</span>
        </div>
      </div>
    </div>
  </div>

  <!-- Loading State -->
  {#if loading}
    <div class="flex flex-col items-center justify-center py-20 bg-white dark:bg-[#121827] rounded-xl border border-[#e5e0d8] dark:border-[#1e293b]">
      <div class="animate-spin rounded-full h-8 w-8 border-3 border-[#e5e0d8] border-t-[#002d72] dark:border-slate-800 dark:border-t-[#8cc8ea] mb-3"></div>
      <p class="text-xs text-[#525f7f] dark:text-slate-400 font-mono">Loading classroom schedules for {selectedTerm}...</p>
    </div>
  {:else if scheduleError}
    <!-- Error State -->
    <div role="alert" class="bg-white rounded-xl border border-rose-200 p-8 sm:p-12 text-center shadow-2xs dark:bg-[#121827] dark:border-rose-900/50 space-y-3">
      <AlertTriangle size={30} class="mx-auto text-rose-500 dark:text-rose-400" />
      <h3 class="font-serif text-lg font-bold text-rose-800 dark:text-rose-300">Unable to Load Classroom Schedule</h3>
      <p class="font-sans text-xs text-[#525f7f] dark:text-slate-400 max-w-md mx-auto">{scheduleError}</p>
      <button
        type="button"
        onclick={selectedTerm ? fetchSchedule : fetchInitialData}
        class="px-4 py-2 bg-[#002d72] text-white rounded-lg text-xs font-semibold hover:bg-[#001b44] transition-colors cursor-pointer font-mono"
      >
        Retry
      </button>
    </div>
  {:else if totalVisibleRooms === 0}
    <!-- Empty State -->
    <div class="bg-white rounded-xl border border-[#e5e0d8] p-12 text-center shadow-2xs dark:bg-[#121827] dark:border-[#1e293b]">
      <AlertTriangle size={32} class="mx-auto text-[#c5a059] mb-3 opacity-80" />
      <h3 class="font-serif text-lg font-bold text-[#002d72] dark:text-slate-200">No Classrooms Match Current Filters</h3>
      <p class="font-sans text-xs text-[#525f7f] dark:text-slate-400 mt-1 max-w-md mx-auto">
        {#if availabilityFilter === 'conflicts'}
          No timetable conflicts were detected on <strong>{dayLabels[activeDay]}</strong> for your selected campus/building filters.
        {:else if availabilityFilter === 'free' && selectedHour !== null}
          No classrooms are free at <strong>Slot {selectedHour}</strong> on <strong>{dayLabels[activeDay]}</strong> matching these filters.
        {:else}
          No classrooms found matching the term, campus, building, room search, or department filters.
        {/if}
      </p>
      <button
        onclick={resetAllFilters}
        class="mt-4 px-4 py-2 bg-[#002d72] text-white rounded-lg text-xs font-semibold hover:bg-[#002d72]/90 transition-colors cursor-pointer font-mono"
      >
        Reset All Filters
      </button>
    </div>
  {:else}
    <!-- Matrix Table -->
    <div class="bg-white rounded-xl border border-[#e5e0d8] shadow-2xs overflow-hidden dark:bg-[#121827] dark:border-[#1e293b]">
      <div class="p-3 bg-[#faf8f5] dark:bg-[#0f172a] border-b border-[#e5e0d8] dark:border-[#1e293b] flex items-center justify-between text-xs text-[#525f7f] dark:text-slate-400">
        <span class="font-mono">
          Showing <strong>{totalVisibleRooms}</strong> {totalVisibleRooms === 1 ? "classroom" : "classrooms"} across <strong>{campusGroups.length}</strong> {campusGroups.length === 1 ? "campus" : "campuses"} & <strong>{buildingGroups.length}</strong> {buildingGroups.length === 1 ? "building" : "buildings"}
        </span>
        {#if selectedHour !== null}
          <span class="font-mono px-2 py-0.5 rounded bg-[#002d72]/10 text-[#002d72] dark:bg-[#8cc8ea]/15 dark:text-[#8cc8ea]">
            Focusing Slot {selectedHour}
          </span>
        {/if}
      </div>

      <div class="overflow-x-auto custom-scrollbar" role="region" aria-labelledby="classroom-matrix-caption">
        <table class="w-max min-w-full border-collapse">
          <caption id="classroom-matrix-caption" class="sr-only">Classroom occupancy matrix across Boğaziçi campuses</caption>
          <thead>
            <tr class="bg-[#f3efe6]/90 border-b border-[#e5e0d8] dark:bg-[#0a0e1a] dark:border-[#1e293b] sticky top-0 z-20">
              <th scope="col" class="p-3 text-left font-mono text-[11px] font-bold text-[#525f7f] dark:text-slate-400 uppercase border-r border-[#e5e0d8] dark:border-[#1e293b] w-44 sm:w-52 sticky left-0 z-30 bg-[#f3efe6] dark:bg-[#0a0e1a] shadow-2xs">
                Room / Hour
              </th>
              {#each hours as hour (hour)}
                <th scope="col" class="p-2.5 text-center font-mono text-[11px] font-bold uppercase min-w-[78px] sm:min-w-[96px] {
                  selectedHour === hour 
                    ? 'bg-[#002d72]/15 text-[#002d72] dark:bg-[#8cc8ea]/20 dark:text-[#8cc8ea]' 
                    : 'text-[#525f7f] dark:text-slate-400'
                }">
                  <div>Slot {hour}</div>
                  <div class="text-[9px] font-normal opacity-70">{hour + 8 < 10 ? '0' : ''}{hour + 8}:00</div>
                </th>
              {/each}
            </tr>
          </thead>
          {#each campusGroups as cGroup, cIdx (cGroup.campus)}
            <tbody class={cIdx > 0 ? "deferred-campus-section" : undefined}>
              <!-- Campus Section Header Row -->
              <tr class="bg-[#002d72] text-white dark:bg-[#1a2333] border-t-2 border-b border-[#002d72] dark:border-[#2b3a51]">
                <td colspan={15} class="py-2.5 px-3 bg-[#002d72] dark:bg-[#1a2333]">
                  <div class="sticky left-3 inline-flex items-center space-x-2">
                    <span class="font-mono text-xs font-bold uppercase tracking-wider text-white dark:text-[#8cc8ea]">
                      {CAMPUS_DISPLAY_LABELS[cGroup.campus] ?? `${cGroup.campus} Kampüs`}
                    </span>
                    <span class="font-mono text-[10px] text-white/80 dark:text-slate-300">
                      ({cGroup.buildings.length} {cGroup.buildings.length === 1 ? 'building' : 'buildings'}, {cGroup.totalRooms} {cGroup.totalRooms === 1 ? 'room' : 'rooms'})
                    </span>
                  </div>
                </td>
              </tr>

              <!-- Buildings within this Campus -->
              {#each cGroup.buildings as group (`${cGroup.campus}:${group.building}`)}
                <!-- Building Row Header -->
                <tr class="bg-[#ede8dc]/85 border-y border-[#dfd9cc] dark:bg-[#0d1322] dark:border-[#1e293b]/80">
                  <td colspan={15} class="py-2 px-3 bg-[#ede8dc] dark:bg-[#0d1322]">
                    <div class="sticky left-3 inline-flex items-center space-x-2 flex-wrap gap-y-1">
                      <Building2 size={13} class="text-[#002d72] dark:text-[#8cc8ea] shrink-0" />
                      <span class="font-mono text-xs font-bold text-[#002d72] dark:text-[#8cc8ea] uppercase tracking-wide">{group.building}</span>
                      <span class="font-mono text-[10px] text-[#525f7f] dark:text-slate-400 font-semibold">({group.rooms.length} {group.rooms.length === 1 ? 'room' : 'rooms'})</span>
                    </div>
                  </td>
                </tr>

                <!-- Room Rows within this Building -->
                {#each group.rooms as room (`${cGroup.campus}:${group.building}:${room}`)}
                  <tr class="border-b border-[#e5e0d8] hover:bg-[#f3efe6]/40 transition-colors dark:border-[#1e293b] dark:hover:bg-slate-800/40">
                    <td
                      title="{room} · {group.building} · {cGroup.campus}"
                      class="p-3 text-xs font-mono font-bold text-[#161e2e] dark:text-slate-200 border-r border-[#e5e0d8] dark:border-[#1e293b] bg-[#f3efe6] dark:bg-[#0a0e1a] sticky left-0 z-10 max-w-[140px] sm:max-w-[208px] shadow-2xs"
                    >
                      <div class="flex flex-col min-w-0">
                        <span class="truncate">{room}</span>
                        <span class="text-[9px] font-normal text-[#525f7f] dark:text-slate-400 truncate">{group.building}</span>
                      </div>
                    </td>
                    {#each hours as hour (hour)}
                      {@const slots = slotMap.get(`${room}|${hour}`)}
                      {@const isFocusedHour = selectedHour === hour}
                      <td class="p-1 text-center h-14 sm:h-16 {isFocusedHour ? 'bg-[#002d72]/5 dark:bg-[#8cc8ea]/5' : ''}">
                        {#if !slots || slots.length === 0}
                          <div class="h-full w-full bg-[#faf8f5]/40 dark:bg-[#0a0e1a]/40 rounded-lg border border-transparent flex items-center justify-center">
                            <span class="w-1 h-1 rounded-full bg-slate-300 dark:bg-slate-700"></span>
                          </div>
                        {:else if slots.length === 1}
                          {@const slotItem = slots[0]}
                          {@const slotKind = normalizeSessionKind(slotItem.session_type, slotItem.slot_title)}
                          {@const slotMeta = SESSION_KIND_META[slotKind]}
                          <div
                            class="h-full w-full border rounded-lg p-1 flex flex-col justify-center items-center shadow-2xs {slotMeta.cellClass}"
                            title="{slotItem.course_code}{slotItem.section ? `.${slotItem.section}` : ''} • {slotMeta.label} ({slotItem.dept_kisaadi})"
                          >
                            <span class="font-mono text-[9px] sm:text-[10px] font-bold leading-tight truncate max-w-[85px]">
                              {slotItem.course_code}{slotItem.section ? `.${slotItem.section}` : ""}
                            </span>
                            <div class="flex items-center gap-1 mt-0.5">
                              {#if slotKind !== "class"}
                                <span class="font-mono text-[7px] font-bold uppercase px-1 rounded border {slotMeta.badgeClass}">
                                  {slotMeta.shortLabel}
                                </span>
                              {/if}
                              <span class="font-mono text-[7px] sm:text-[8px] opacity-80 uppercase font-semibold">{slotItem.dept_kisaadi}</span>
                            </div>
                          </div>
                        {:else}
                          <!-- Multi-Course Collision / Double Booking -->
                          <div 
                            class="h-full w-full bg-amber-500/15 border border-amber-500/70 rounded-lg p-1 flex flex-col justify-between items-center shadow-2xs dark:bg-amber-950/50 dark:border-amber-500/70 relative overflow-hidden"
                            title="Conflict: {slots.map(s => {
                              const k = normalizeSessionKind(s.session_type, s.slot_title);
                              return `${s.course_code}${s.section ? `.${s.section}` : ''} [${SESSION_KIND_META[k].label}] (${s.dept_kisaadi})`;
                            }).join(' vs ')}"
                          >
                            <div class="flex items-center space-x-0.5 text-[7px] font-bold text-amber-700 dark:text-amber-300 uppercase leading-none mb-0.5">
                              <AlertTriangle size={8} class="text-amber-600 dark:text-amber-400 shrink-0" />
                              <span>Conflict ({slots.length})</span>
                            </div>
                            <div class="w-full flex flex-col items-center gap-0.5 overflow-hidden">
                              {#each slots as slot, sIdx (`${slot.course_code}-${slot.section ?? ""}-${slot.session_type ?? ""}-${slot.dept_kisaadi}-${sIdx}`)}
                                {@const cKind = normalizeSessionKind(slot.session_type, slot.slot_title)}
                                <div class="font-mono text-[8px] sm:text-[9px] font-bold text-amber-950 dark:text-amber-100 truncate max-w-[88px] leading-tight">
                                  {slot.course_code}{slot.section ? `.${slot.section}` : ""}{#if cKind !== "class"} <span class="text-[7px] uppercase">[{SESSION_KIND_META[cKind].shortLabel}]</span>{/if} <span class="text-[7px] font-normal text-amber-800 dark:text-amber-300">({slot.dept_kisaadi})</span>
                                </div>
                              {/each}
                            </div>
                          </div>
                        {/if}
                      </td>
                    {/each}
                  </tr>
                {/each}
              {/each}
            </tbody>
            {/each}
        </table>
      </div>
    </div>
  {/if}
</div>
