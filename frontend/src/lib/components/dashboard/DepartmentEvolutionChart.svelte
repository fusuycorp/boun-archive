<script lang="ts">
  import { onMount } from "svelte";
  import {
    Chart,
    LineController,
    LineElement,
    PointElement,
    LinearScale,
    CategoryScale,
    Filler,
    Tooltip,
    Legend,
    type ChartData,
    type ChartOptions
  } from "chart.js";
  import { Line } from "svelte-chartjs";
  import { Plus, RotateCcw, Search, X } from "lucide-svelte";
  import { compareLocaleTr, compileFoldedQuery, matchesFoldedFields } from "$lib/utils";
  import type { DepartmentEvolution } from "$lib/types";

  Chart.register(
    LineController,
    LineElement,
    PointElement,
    LinearScale,
    CategoryScale,
    Filler,
    Tooltip,
    Legend
  );

  type ViewMode = "departments" | "total";

  const MAX_SELECTED = 8;
  const LIGHT_PALETTE = [
    "#002d72",
    "#0284c7",
    "#c5a059",
    "#0d9488",
    "#d97706",
    "#7c3aed",
    "#e11d48",
    "#475569"
  ] as const;
  const DARK_PALETTE = [
    "#60a5fa",
    "#38bdf8",
    "#eab308",
    "#2dd4bf",
    "#fb923c",
    "#a78bfa",
    "#fb7185",
    "#94a3b8"
  ] as const;

  interface Props {
    evolutionData: DepartmentEvolution;
  }

  let { evolutionData }: Props = $props();

  let viewMode = $state<ViewMode>("departments");
  let customSelection = $state<string[] | null>(null);
  let pickerOpen = $state(false);
  let searchQuery = $state("");
  let isDark = $state(false);
  let pickerContainer = $state<HTMLDivElement | null>(null);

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

    const handleDocClick = (event: MouseEvent) => {
      if (pickerOpen && pickerContainer && !pickerContainer.contains(event.target as Node)) {
        pickerOpen = false;
      }
    };
    const handleKeydown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && pickerOpen) {
        pickerOpen = false;
      }
    };

    document.addEventListener("click", handleDocClick);
    document.addEventListener("keydown", handleKeydown);

    return () => {
      observer.disconnect();
      document.removeEventListener("click", handleDocClick);
      document.removeEventListener("keydown", handleKeydown);
    };
  });

  // Deterministic volume ranking (resilient even if an older cached response is unsorted)
  const rankedDepartments = $derived.by(() => {
    const depts = evolutionData.departments ?? {};
    const years = evolutionData.years ?? [];
    return Object.keys(depts)
      .filter((code) => code.trim().length > 0)
      .map((code) => {
        const series = depts[code] ?? {};
        let total = 0;
        for (const y of years) total += series[y] ?? 0;
        return { code, total };
      })
      .sort((a, b) => b.total - a.total || compareLocaleTr(a.code, b.code));
  });

  const topFiveCodes = $derived(rankedDepartments.slice(0, 5).map((d) => d.code));

  const activeDepts = $derived.by(() => {
    if (customSelection === null) return topFiveCodes;
    const valid = new Set(rankedDepartments.map((d) => d.code));
    return customSelection.filter((code) => valid.has(code));
  });

  const compiledSearchQuery = $derived(compileFoldedQuery(searchQuery));

  const filteredCandidates = $derived.by(() => {
    const selected = new Set(activeDepts);
    return rankedDepartments
      .filter((d) => !selected.has(d.code) && matchesFoldedFields([d.code], compiledSearchQuery))
      .slice(0, 40);
  });

  const palette = $derived(isDark ? DARK_PALETTE : LIGHT_PALETTE);

  const universityTotals = $derived.by(() => {
    const years = evolutionData.years ?? [];
    const depts = evolutionData.departments ?? {};
    const codes = Object.keys(depts);
    return years.map((y) => {
      let sum = 0;
      for (const code of codes) sum += depts[code]?.[y] ?? 0;
      return sum;
    });
  });

  const peakTotal = $derived.by(() => {
    const years = evolutionData.years ?? [];
    let bestYear = "";
    let bestCount = 0;
    for (let i = 0; i < years.length; i++) {
      if (universityTotals[i] > bestCount) {
        bestCount = universityTotals[i];
        bestYear = years[i];
      }
    }
    return bestCount > 0 ? { year: bestYear, count: bestCount } : null;
  });

  const chartData = $derived.by<ChartData<"line", number[], string>>(() => {
    const years = evolutionData.years ?? [];
    if (viewMode === "total") {
      const color = palette[0];
      return {
        labels: years,
        datasets: [
          {
            label: "All Departments",
            data: universityTotals,
            borderColor: color,
            backgroundColor: isDark ? "rgba(96, 165, 250, 0.16)" : "rgba(0, 45, 114, 0.10)",
            borderWidth: 2.25,
            fill: true,
            tension: 0.25,
            pointRadius: 0,
            pointHoverRadius: 4,
            pointHoverBackgroundColor: color,
            pointHoverBorderColor: isDark ? "#0f172a" : "#ffffff",
            pointHoverBorderWidth: 2
          }
        ]
      };
    }

    const singleSeries = activeDepts.length === 1;
    return {
      labels: years,
      datasets: activeDepts.map((dept, i) => {
        const color = palette[i % palette.length];
        return {
          label: dept,
          data: years.map((y) => evolutionData.departments[dept]?.[y] ?? 0),
          borderColor: color,
          backgroundColor: `${color}22`,
          borderWidth: 2,
          fill: singleSeries,
          tension: 0.25,
          pointRadius: 0,
          pointHoverRadius: 4,
          pointHoverBackgroundColor: color,
          pointHoverBorderColor: isDark ? "#0f172a" : "#ffffff",
          pointHoverBorderWidth: 2
        };
      })
    };
  });

  const chartOptions = $derived.by<ChartOptions<"line">>(() => {
    const tickColor = isDark ? "#94a3b8" : "#525f7f";
    const gridColor = isDark ? "rgba(148, 163, 184, 0.12)" : "rgba(82, 95, 127, 0.12)";
    return {
      responsive: true,
      maintainAspectRatio: false,
      animation: { duration: 220 },
      interaction: {
        mode: "index",
        intersect: false
      },
      plugins: {
        legend: { display: false },
        tooltip: {
          backgroundColor: isDark ? "rgba(15, 23, 42, 0.96)" : "rgba(255, 255, 255, 0.97)",
          titleColor: isDark ? "#f1f5f9" : "#002d72",
          bodyColor: isDark ? "#cbd5e1" : "#334155",
          borderColor: isDark ? "#334155" : "#e5e0d8",
          borderWidth: 1,
          padding: 10,
          usePointStyle: true,
          boxPadding: 4,
          titleFont: { family: "IBM Plex Mono, monospace", size: 11, weight: "bold" },
          bodyFont: { family: "IBM Plex Mono, monospace", size: 11 },
          callbacks: {
            title: (items) => (items[0]?.label ? `Academic Year ${items[0].label}` : ""),
            label: (ctx) => {
              const val = typeof ctx.parsed.y === "number" ? ctx.parsed.y.toLocaleString() : "0";
              return ` ${ctx.dataset.label}: ${val}`;
            }
          }
        }
      },
      scales: {
        x: {
          grid: { display: false },
          border: { color: gridColor },
          ticks: {
            color: tickColor,
            maxTicksLimit: 10,
            maxRotation: 0,
            font: { family: "IBM Plex Mono, monospace", size: 10 }
          }
        },
        y: {
          beginAtZero: true,
          border: { display: false },
          grid: { color: gridColor },
          ticks: {
            color: tickColor,
            maxTicksLimit: 6,
            font: { family: "IBM Plex Mono, monospace", size: 10 },
            callback: (val) => Number(val).toLocaleString()
          }
        }
      }
    };
  });

  function removeDept(code: string) {
    const next = activeDepts.filter((d) => d !== code);
    customSelection = next;
  }

  function addDept(code: string) {
    if (activeDepts.includes(code) || activeDepts.length >= MAX_SELECTED) return;
    customSelection = [...activeDepts, code];
    searchQuery = "";
    if (customSelection.length >= MAX_SELECTED) {
      pickerOpen = false;
    }
  }

  function resetTopFive() {
    customSelection = null;
    pickerOpen = false;
    searchQuery = "";
  }
</script>

<div class="w-full flex flex-col gap-3">
  <!-- Controls Row -->
  <div class="flex flex-wrap items-center justify-between gap-2">
    <div
      class="inline-flex rounded-lg p-0.5 bg-[#f3efe6] dark:bg-slate-800/80 border border-[#e5e0d8] dark:border-slate-700/80"
      role="tablist"
      aria-label="Evolution chart view mode"
    >
      <button
        type="button"
        role="tab"
        aria-selected={viewMode === "departments"}
        onclick={() => (viewMode = "departments")}
        class="px-2.5 py-1 rounded-md text-[11px] font-semibold transition-colors cursor-pointer {viewMode === 'departments'
          ? 'bg-white text-[#002d72] shadow-2xs dark:bg-slate-900 dark:text-[#8cc8ea]'
          : 'text-[#525f7f] hover:text-[#002d72] dark:text-slate-400 dark:hover:text-slate-200'}"
      >
        Departments
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={viewMode === "total"}
        onclick={() => {
          viewMode = "total";
          pickerOpen = false;
        }}
        class="px-2.5 py-1 rounded-md text-[11px] font-semibold transition-colors cursor-pointer {viewMode === 'total'
          ? 'bg-white text-[#002d72] shadow-2xs dark:bg-slate-900 dark:text-[#8cc8ea]'
          : 'text-[#525f7f] hover:text-[#002d72] dark:text-slate-400 dark:hover:text-slate-200'}"
      >
        University Total
      </button>
    </div>

    {#if viewMode === "departments"}
      <div class="flex items-center gap-1.5">
        {#if customSelection !== null}
          <button
            type="button"
            onclick={resetTopFive}
            class="inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11px] font-medium text-[#525f7f] hover:text-[#002d72] hover:bg-[#f3efe6] dark:text-slate-400 dark:hover:text-slate-200 dark:hover:bg-slate-800 transition-colors cursor-pointer"
            title="Reset to top 5 departments by volume"
          >
            <RotateCcw size={11} />
            <span>Top 5</span>
          </button>
        {/if}

        <div class="relative" bind:this={pickerContainer}>
          <button
            type="button"
            disabled={activeDepts.length >= MAX_SELECTED}
            onclick={() => (pickerOpen = !pickerOpen)}
            aria-expanded={pickerOpen}
            aria-haspopup="listbox"
            class="inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-[11px] font-semibold border border-[#e5e0d8] dark:border-slate-700 bg-white dark:bg-slate-900 text-[#002d72] dark:text-[#8cc8ea] hover:border-[#0080c9] dark:hover:border-[#8cc8ea] disabled:opacity-45 disabled:cursor-not-allowed transition-colors cursor-pointer"
          >
            <Plus size={12} />
            <span>Compare ({activeDepts.length}/{MAX_SELECTED})</span>
          </button>

          {#if pickerOpen}
            <div
              class="absolute right-0 mt-1.5 w-56 rounded-lg border border-[#e5e0d8] dark:border-slate-700 bg-white dark:bg-[#0f172a] shadow-lg z-30 overflow-hidden"
            >
              <div class="p-2 border-b border-[#e5e0d8] dark:border-slate-800 flex items-center gap-1.5">
                <Search size={13} class="text-[#8a94a6] shrink-0" />
                <input
                  type="text"
                  bind:value={searchQuery}
                  placeholder="Filter department code..."
                  aria-label="Filter department code"
                  class="w-full bg-transparent text-xs text-[#161e2e] dark:text-slate-100 placeholder:text-[#8a94a6] focus:outline-none"
                />
              </div>
              <div class="max-h-48 overflow-y-auto py-1" role="listbox" aria-label="Available departments">
                {#if filteredCandidates.length === 0}
                  <p class="px-3 py-2 text-[11px] text-[#8a94a6] text-center">No matching departments</p>
                {:else}
                  {#each filteredCandidates as dept (dept.code)}
                    <button
                      type="button"
                      role="option"
                      aria-selected={false}
                      onclick={() => addDept(dept.code)}
                      class="w-full px-3 py-1.5 text-left text-xs flex items-center justify-between hover:bg-[#f3efe6] dark:hover:bg-slate-800 transition-colors cursor-pointer"
                    >
                      <span class="font-mono font-semibold text-[#002d72] dark:text-slate-100">{dept.code}</span>
                      <span class="font-mono text-[10px] text-[#525f7f] dark:text-slate-400">
                        {dept.total.toLocaleString()}
                      </span>
                    </button>
                  {/each}
                {/if}
              </div>
            </div>
          {/if}
        </div>
      </div>
    {:else if peakTotal}
      <span class="font-mono text-[11px] text-[#525f7f] dark:text-slate-400">
        Peak: <strong class="text-[#002d72] dark:text-slate-200">{peakTotal.year}</strong> ({peakTotal.count.toLocaleString()} offerings)
      </span>
    {/if}
  </div>

  <!-- Active Department Chips (serves as interactive legend) -->
  {#if viewMode === "departments"}
    <div class="flex flex-wrap items-center gap-1.5 min-h-[26px]">
      {#each activeDepts as dept, i (dept)}
        {@const color = palette[i % palette.length]}
        <span
          class="inline-flex items-center gap-1.5 pl-2 pr-1.5 py-0.5 rounded-full text-[11px] font-mono font-semibold border border-[#e5e0d8] dark:border-slate-700/80 bg-[#faf8f5] dark:bg-slate-900/70 text-[#161e2e] dark:text-slate-200"
        >
          <span class="w-2 h-2 rounded-full shrink-0" style="background-color: {color}"></span>
          <span>{dept}</span>
          <button
            type="button"
            onclick={() => removeDept(dept)}
            aria-label="Remove {dept} from chart"
            class="p-0.5 rounded-full text-[#8a94a6] hover:text-[#161e2e] dark:hover:text-white hover:bg-[#e5e0d8]/60 dark:hover:bg-slate-700 transition-colors cursor-pointer"
          >
            <X size={11} />
          </button>
        </span>
      {/each}
    </div>
  {/if}

  <!-- Chart Canvas -->
  {#if viewMode === "departments" && activeDepts.length === 0}
    <div class="h-[240px] sm:h-[270px] flex flex-col items-center justify-center text-center rounded-lg border border-dashed border-[#e5e0d8] dark:border-slate-700 p-4 gap-2">
      <p class="text-xs text-[#525f7f] dark:text-slate-400">No departments selected.</p>
      <button
        type="button"
        onclick={resetTopFive}
        class="text-xs font-semibold text-[#0080c9] dark:text-[#8cc8ea] hover:underline cursor-pointer"
      >
        Restore Top 5 Departments
      </button>
    </div>
  {:else}
    <div class="w-full h-[240px] sm:h-[270px] relative">
      <Line data={chartData} options={chartOptions} />
    </div>
  {/if}
</div>
