<script lang="ts">
  import { onMount } from "svelte";
  import { AlertTriangle, RefreshCw } from "lucide-svelte";
  import { API_BASE } from "$lib/config";
  import { formatSlotTime } from "$lib/utils";
  import type { SchedulingHeatmapSlot } from "$lib/types";

  type DecadeKey = "all" | number;
  type FetchState = "idle" | "loading" | "error";

  interface ActiveCell {
    day: string;
    hour: number;
    count: number;
  }

  interface Props {
    initialData: SchedulingHeatmapSlot[];
    decades: number[];
    isRetrying?: boolean;
    onRetry: () => void;
  }

  const DAYS = ["M", "T", "W", "Th", "F", "St", "Su"] as const;
  const VALID_DAY_SET = new Set<string>(DAYS);
  const DAY_SHORT: Record<string, string> = {
    M: "Mon",
    T: "Tue",
    W: "Wed",
    Th: "Thu",
    F: "Fri",
    St: "Sat",
    Su: "Sun"
  };
  const DAY_FULL: Record<string, string> = {
    M: "Monday",
    T: "Tuesday",
    W: "Wednesday",
    Th: "Thursday",
    F: "Friday",
    St: "Saturday",
    Su: "Sunday"
  };
  const HOURS = Array.from({ length: 14 }, (_, i) => i + 1);
  const FETCH_TIMEOUT_MS = 10_000;
  const MAX_CACHE_ENTRIES = 12;

  let { initialData, decades, isRetrying = false, onRetry }: Props = $props();

  let selectedDecade = $state<DecadeKey>("all");
  let fetchState = $state<FetchState>("idle");
  let remoteData = $state<SchedulingHeatmapSlot[] | null>(null);
  let activeCell = $state<ActiveCell | null>(null);
  let isDark = $state(false);

  const decadeCache = new Map<number, SchedulingHeatmapSlot[]>();
  let activeController: AbortController | null = null;
  let requestSeq = 0;

  // Reset decade cache when parent reloads initialData (e.g. after Retry / invalidateAll)
  $effect(() => {
    void initialData;
    decadeCache.clear();
  });

  onMount(() => {
    const syncTheme = () => {
      isDark = document.documentElement.classList.contains("dark");
    };
    syncTheme();

    const observer = new MutationObserver(syncTheme);
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["class"]
    });

    return () => {
      observer.disconnect();
      activeController?.abort();
      activeController = null;
    };
  });

  const activeRawSlots = $derived(selectedDecade === "all" ? initialData : (remoteData ?? []));

  // Boundary-filter strictly to valid (day_code, 1..14) slots so stale/dirty buckets cannot wash out max
  const heatmapStats = $derived.by(() => {
    const counts = new Map<string, number>();
    let max = 0;
    let total = 0;
    let peak: ActiveCell | null = null;

    for (const slot of activeRawSlots) {
      if (
        !slot ||
        typeof slot.day_code !== "string" ||
        !VALID_DAY_SET.has(slot.day_code) ||
        typeof slot.slot_hour !== "number" ||
        !Number.isInteger(slot.slot_hour) ||
        slot.slot_hour < 1 ||
        slot.slot_hour > 14 ||
        typeof slot.count !== "number" ||
        !Number.isFinite(slot.count) ||
        slot.count <= 0
      ) {
        continue;
      }
      const key = `${slot.day_code}|${slot.slot_hour}`;
      const nextCount = (counts.get(key) ?? 0) + slot.count;
      counts.set(key, nextCount);
      total += slot.count;
      if (nextCount > max) {
        max = nextCount;
        peak = { day: slot.day_code, hour: slot.slot_hour, count: nextCount };
      }
    }

    return { counts, max, total, peak };
  });

  async function selectDecade(decade: DecadeKey) {
    activeController?.abort();
    activeController = null;
    const seq = ++requestSeq;
    selectedDecade = decade;
    activeCell = null;

    if (decade === "all") {
      remoteData = null;
      fetchState = "idle";
      return;
    }

    const cached = decadeCache.get(decade);
    if (cached !== undefined) {
      remoteData = cached;
      fetchState = "idle";
      return;
    }

    fetchState = "loading";
    const controller = new AbortController();
    activeController = controller;
    const timeoutId = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);

    try {
      const res = await fetch(
        `${API_BASE}/v1/analytics/macro/scheduling-heatmap?decade=${encodeURIComponent(String(decade))}`,
        { signal: controller.signal }
      );
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      const parsed: unknown = await res.json();
      if (!Array.isArray(parsed)) {
        throw new Error("Unexpected heatmap payload shape");
      }
      if (seq !== requestSeq) return;

      if (decadeCache.size >= MAX_CACHE_ENTRIES) {
        const oldestKey = decadeCache.keys().next().value;
        if (oldestKey !== undefined) decadeCache.delete(oldestKey);
      }
      const slots = parsed as SchedulingHeatmapSlot[];
      decadeCache.set(decade, slots);
      remoteData = slots;
      fetchState = "idle";
    } catch (err) {
      if (seq !== requestSeq) return;
      if (err instanceof DOMException && err.name === "AbortError" && activeController !== controller) {
        return;
      }
      remoteData = null;
      fetchState = "error";
    } finally {
      clearTimeout(timeoutId);
      if (activeController === controller) {
        activeController = null;
      }
    }
  }

  function retryCurrent() {
    if (selectedDecade === "all") {
      onRetry();
      return;
    }
    decadeCache.delete(selectedDecade);
    void selectDecade(selectedDecade);
  }

  function getSlotCount(day: string, hour: number): number {
    return heatmapStats.counts.get(`${day}|${hour}`) ?? 0;
  }

  function getCellStyle(count: number): string {
    if (count <= 0 || heatmapStats.max <= 0) return "";
    // Perceptual sqrt ramp prevents high mid-day peaks from washing out evening/weekend patterns
    const intensity = Math.sqrt(count / heatmapStats.max);
    const alpha = (0.16 + intensity * 0.84).toFixed(3);
    return isDark
      ? `background-color: rgba(56, 189, 248, ${alpha});`
      : `background-color: rgba(0, 128, 201, ${alpha});`;
  }

  function formatStartHour(hour: number): string {
    return `${(8 + hour).toString().padStart(2, "0")}:00`;
  }

  function formatShare(count: number): string {
    if (heatmapStats.total <= 0) return "0.0%";
    return `${((count / heatmapStats.total) * 100).toFixed(1)}%`;
  }
</script>

<div class="flex-1 flex flex-col gap-3">
  <!-- Decade Filter Strip -->
  {#if decades.length > 0}
    <div class="flex flex-wrap items-center gap-1" role="group" aria-label="Filter heatmap by decade">
      <button
        type="button"
        aria-pressed={selectedDecade === "all"}
        onclick={() => selectDecade("all")}
        class="px-2 py-0.5 rounded-md font-mono text-[10px] font-semibold transition-colors cursor-pointer {selectedDecade === 'all'
          ? 'bg-[#002d72] text-white dark:bg-[#8cc8ea] dark:text-[#0a0e1a]'
          : 'bg-[#f3efe6] text-[#525f7f] hover:text-[#002d72] dark:bg-slate-800/80 dark:text-slate-400 dark:hover:text-slate-100'}"
      >
        All
      </button>
      {#each decades as decade (decade)}
        <button
          type="button"
          aria-pressed={selectedDecade === decade}
          onclick={() => selectDecade(decade)}
          class="px-2 py-0.5 rounded-md font-mono text-[10px] font-semibold transition-colors cursor-pointer {selectedDecade === decade
            ? 'bg-[#002d72] text-white dark:bg-[#8cc8ea] dark:text-[#0a0e1a]'
            : 'bg-[#f3efe6] text-[#525f7f] hover:text-[#002d72] dark:bg-slate-800/80 dark:text-slate-400 dark:hover:text-slate-100'}"
        >
          {decade}s
        </button>
      {/each}
    </div>
  {/if}

  <!-- Matrix Body -->
  <div class="flex-1 flex flex-col justify-center">
    {#if isRetrying || fetchState === "loading"}
      <div class="flex items-center justify-center h-56" role="status" aria-label="Loading scheduling heatmap">
        <div class="animate-spin rounded-full h-7 w-7 border-b-2 border-[#002d72] dark:border-[#8cc8ea]"></div>
      </div>
    {:else if fetchState === "error"}
      <div class="flex flex-col items-center justify-center h-56 text-center p-6 space-y-2 text-[#525f7f] dark:text-slate-400">
        <AlertTriangle size={24} class="opacity-40" />
        <p class="text-xs">Failed to load {selectedDecade === "all" ? "scheduling" : `${selectedDecade}s`} heatmap.</p>
        <button
          type="button"
          onclick={retryCurrent}
          class="inline-flex items-center gap-1 text-xs font-semibold text-[#0080c9] dark:text-[#8cc8ea] hover:underline cursor-pointer"
        >
          <RefreshCw size={12} />
          <span>Retry</span>
        </button>
      </div>
    {:else if heatmapStats.total === 0}
      <div class="flex flex-col items-center justify-center h-56 text-center p-6 space-y-2 text-[#525f7f] dark:text-slate-400">
        <AlertTriangle size={24} class="opacity-40" />
        <p class="text-xs">
          {selectedDecade === "all"
            ? "Scheduling heatmap data unavailable."
            : `No scheduled slot records logged for the ${selectedDecade}s.`}
        </p>
        {#if selectedDecade === "all"}
          <button
            type="button"
            onclick={onRetry}
            class="text-xs font-semibold text-[#0080c9] dark:text-[#8cc8ea] hover:underline cursor-pointer"
          >
            Retry
          </button>
        {:else}
          <button
            type="button"
            onclick={() => selectDecade("all")}
            class="text-xs font-semibold text-[#0080c9] dark:text-[#8cc8ea] hover:underline cursor-pointer"
          >
            View All Time
          </button>
        {/if}
      </div>
    {:else}
      <div class="overflow-x-auto no-scrollbar">
        <table
          class="w-full border-separate border-spacing-[2px] sm:border-spacing-[3px] min-w-[260px]"
          aria-label="Campus scheduling heatmap by day and hour"
        >
          <thead>
            <tr>
              <th class="w-14 sm:w-16 text-right pr-1.5 font-mono text-[9px] font-semibold text-[#8a94a6] dark:text-slate-500 uppercase">
                Slot
              </th>
              {#each DAYS as day (day)}
                <th
                  scope="col"
                  title={DAY_FULL[day]}
                  class="p-0.5 font-mono text-[9px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider text-center"
                >
                  {day}
                </th>
              {/each}
            </tr>
          </thead>
          <tbody>
            {#each HOURS as hour (hour)}
              <tr>
                <th
                  scope="row"
                  class="text-right pr-1.5 font-mono text-[9px] font-semibold text-[#8a94a6] dark:text-slate-500 whitespace-nowrap leading-none"
                >
                  <span class="text-[#525f7f] dark:text-slate-400">{hour}</span>
                  <span class="opacity-65 ml-1">{formatStartHour(hour)}</span>
                </th>
                {#each DAYS as day (day)}
                  {@const count = getSlotCount(day, hour)}
                  {@const isSelected = activeCell?.day === day && activeCell?.hour === hour}
                  <td class="p-0">
                    <button
                      type="button"
                      aria-label="{DAY_FULL[day]} {formatSlotTime(hour)}: {count.toLocaleString()} scheduled slots ({formatShare(count)})"
                      onmouseenter={() => (activeCell = { day, hour, count })}
                      onmouseleave={() => (activeCell = null)}
                      onfocus={() => (activeCell = { day, hour, count })}
                      onblur={() => (activeCell = null)}
                      onclick={() => (activeCell = { day, hour, count })}
                      style={getCellStyle(count)}
                      class="block w-full h-4 sm:h-[18px] rounded-[4px] border transition-transform cursor-pointer focus:outline-none focus:ring-2 focus:ring-[#c5a059] hover:ring-1 hover:ring-[#c5a059] {count === 0
                        ? 'bg-[#f3efe6]/70 dark:bg-slate-800/50 border-[#e5e0d8]/80 dark:border-slate-800'
                        : 'border-transparent'} {isSelected ? 'ring-1 ring-[#c5a059] scale-[1.06]' : ''}"
                    ></button>
                  </td>
                {/each}
              </tr>
            {/each}
          </tbody>
        </table>
      </div>

      <!-- Non-Clipping Live Readout Bar -->
      <div
        class="mt-3 px-2.5 py-1.5 rounded-lg bg-[#faf8f5] dark:bg-slate-900/70 border border-[#e5e0d8] dark:border-slate-800 font-mono text-[10px] text-[#525f7f] dark:text-slate-300 flex items-center justify-between gap-2 min-h-[28px]"
        aria-live="polite"
      >
        {#if activeCell}
          <span class="truncate">
            <strong class="text-[#002d72] dark:text-slate-100">{DAY_FULL[activeCell.day]}</strong>
            <span class="mx-1 opacity-50">·</span>
            <span>{formatSlotTime(activeCell.hour)}</span>
          </span>
          <span class="shrink-0 font-semibold text-[#0080c9] dark:text-[#38bdf8]">
            {activeCell.count.toLocaleString()}
            <span class="font-normal text-[#8a94a6] dark:text-slate-400">({formatShare(activeCell.count)})</span>
          </span>
        {:else if heatmapStats.peak}
          <span class="truncate">
            Peak:
            <strong class="text-[#002d72] dark:text-slate-100">
              {DAY_SHORT[heatmapStats.peak.day]} {formatSlotTime(heatmapStats.peak.hour)}
            </strong>
          </span>
          <span class="shrink-0 text-[#8a94a6] dark:text-slate-400">
            {heatmapStats.peak.count.toLocaleString()} / {heatmapStats.total.toLocaleString()}
          </span>
        {/if}
      </div>

      <!-- Continuous Perceptual Scale Legend -->
      <div class="flex items-center justify-between gap-2 pt-3 border-t border-[#e5e0d8] dark:border-[#1e293b] mt-3 font-mono text-[10px] text-[#525f7f] dark:text-slate-400">
        <span>0</span>
        <div class="flex-1 flex items-center gap-1">
          <span class="w-3 h-2.5 rounded-[3px] bg-[#f3efe6] dark:bg-slate-800 border border-[#e5e0d8] dark:border-slate-700 shrink-0"></span>
          <div
            class="flex-1 h-2.5 rounded-[3px]"
            style={isDark
              ? "background: linear-gradient(90deg, rgba(56,189,248,0.18), rgba(56,189,248,1));"
              : "background: linear-gradient(90deg, rgba(0,128,201,0.18), rgba(0,128,201,1));"}
          ></div>
        </div>
        <span>{heatmapStats.max.toLocaleString()}</span>
      </div>
    {/if}
  </div>
</div>
