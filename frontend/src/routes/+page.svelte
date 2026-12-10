<script lang="ts">
  import { onMount, type Component } from "svelte";
  import { TrendingUp, LayoutGrid, Award, BookOpen, Calendar, RotateCcw, AlertTriangle } from "lucide-svelte";
  import { invalidateAll } from "$app/navigation";
  import SchedulingHeatmap from "$lib/components/dashboard/SchedulingHeatmap.svelte";
  import type { DepartmentEvolution } from "$lib/types";
  import type { PageData } from './$types';

  type ChartLoadState = "loading" | "ready" | "error";

  let { data }: { data: PageData } = $props();

  let totalCourses = $derived(data.totalCourses);
  let totalDepts = $derived(data.totalDepts);
  let totalTerms = $derived(data.totalTerms);
  let isRetrying = $state(false);
  let EvolutionChartComponent = $state<Component<{ evolutionData: DepartmentEvolution }> | null>(null);
  let chartLoadState = $state<ChartLoadState>("loading");
  let mounted = false;

  // Chart & Heatmap State
  let evolutionData = $derived(data.evolutionData);
  let heatmapData = $derived(data.heatmapData ?? []);

  function loadEvolutionChart() {
    chartLoadState = "loading";
    import("$lib/components/dashboard/DepartmentEvolutionChart.svelte")
      .then((mod) => {
        if (!mounted) return;
        EvolutionChartComponent = mod.default;
        chartLoadState = "ready";
      })
      .catch((e) => {
        console.error("Failed to load evolution chart", e);
        if (mounted) chartLoadState = "error";
      });
  }

  onMount(() => {
    mounted = true;
    loadEvolutionChart();
    return () => {
      mounted = false;
    };
  });

  async function handleRetry() {
    isRetrying = true;
    try {
      await invalidateAll();
    } finally {
      isRetrying = false;
    }
  }

  const hasEvolutionData = $derived(
    Boolean(
      evolutionData &&
        Array.isArray(evolutionData.years) &&
        evolutionData.years.length > 0 &&
        evolutionData.departments &&
        Object.keys(evolutionData.departments).length > 0
    )
  );

  const yearRangeLabel = $derived.by(() => {
    const years = evolutionData?.years ?? [];
    if (years.length === 0) return "1970 – Present";
    const first = years[0];
    const last = years[years.length - 1];
    return first === last ? first : `${first} – ${last}`;
  });

  const availableDecades = $derived.by(() => {
    const years = evolutionData?.years ?? [];
    const set = new Set<number>();
    for (const y of years) {
      const num = parseInt(y, 10);
      if (Number.isInteger(num) && num >= 1900 && num <= 2100) {
        set.add(Math.floor(num / 10) * 10);
      }
    }
    return Array.from(set).sort((a, b) => a - b);
  });

  const hasStatsError = $derived(totalCourses === null && totalDepts === null && totalTerms === null);

  const statsList = $derived([
    { 
      label: "Total Courses", 
      value: totalCourses != null ? totalCourses.toLocaleString() : null, 
      icon: BookOpen, 
      color: "text-[#002d72] bg-[#002d72]/10 dark:text-sky-400 dark:bg-sky-500/10" 
    },
    { 
      label: "Unique Departments", 
      value: totalDepts != null ? totalDepts.toString() : null, 
      icon: Award, 
      color: "text-[#0080c9] bg-[#0080c9]/10 dark:text-sky-300 dark:bg-sky-400/10" 
    },
    { 
      label: "Semesters Logged", 
      value: totalTerms != null ? totalTerms.toString() : null, 
      icon: Calendar, 
      color: "text-[#c5a059] bg-[#c5a059]/15 dark:text-amber-300 dark:bg-amber-400/10" 
    },
    { 
      label: "Historical Range", 
      value: "50+ Years", 
      icon: TrendingUp, 
      color: "text-emerald-600 bg-emerald-50 dark:text-emerald-400 dark:bg-emerald-950/40" 
    }
  ]);
</script>

<svelte:head>
  <title>BOUN Archive • Boğaziçi University Historical Course Catalog & Analytics</title>
  <meta name="description" content="Explore 50+ years of Boğaziçi University course offerings, department evolution trends, instructor histories, classroom schedules, and quota analytics." />
  <meta property="og:title" content="BOUN Archive • Boğaziçi University Historical Course Catalog & Analytics" />
  <meta property="og:description" content="Explore 50+ years of Boğaziçi University course offerings, department evolution trends, instructor histories, classroom schedules, and quota analytics." />
  <meta property="og:type" content="website" />
  <meta property="og:url" content="https://bountools.com/" />
  <link rel="canonical" href="https://bountools.com/" />
</svelte:head>

<div class="space-y-6 sm:space-y-8">
  <div class="flex flex-col sm:flex-row sm:items-end justify-between gap-2">
    <div>
      <h1 class="font-serif text-2xl sm:text-3xl font-bold text-[#002d72] dark:text-slate-50 tracking-tight">University Overview</h1>
      <p class="font-sans text-xs sm:text-sm text-[#525f7f] mt-1 sm:mt-1.5 dark:text-slate-400">Historical offerings, faculty distribution, and scheduling patterns across 50 years.</p>
    </div>
    {#if hasStatsError || data.hasError}
      <button 
        onclick={handleRetry}
        disabled={isRetrying}
        class="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold text-[#002d72] bg-[#002d72]/10 hover:bg-[#002d72]/20 dark:text-[#8cc8ea] dark:bg-[#8cc8ea]/10 dark:hover:bg-[#8cc8ea]/20 rounded-lg transition-colors cursor-pointer disabled:opacity-50 w-fit"
      >
        <RotateCcw size={13} class={isRetrying ? "animate-spin" : ""} />
        <span>{isRetrying ? "Retrying..." : "Retry Overview"}</span>
      </button>
    {/if}
  </div>

  <!-- Stats Grid -->
  <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4 sm:gap-5">
    {#each statsList as stat}
      <div class="bg-white p-4 sm:p-5 rounded-xl border border-[#e5e0d8] shadow-2xs transition-all duration-200 dark:bg-[#121827] dark:border-[#1e293b] hover:border-[#c5a059]/60 dark:hover:border-[#8cc8ea]/40 flex items-center justify-between">
        <div class="space-y-1 sm:space-y-1.5">
          <p class="font-sans text-[10px] sm:text-[11px] text-[#525f7f] font-semibold uppercase tracking-wider dark:text-slate-400">{stat.label}</p>
          {#if isRetrying}
            <div class="h-7 sm:h-8 w-20 sm:w-24 bg-[#f3efe6] animate-pulse rounded dark:bg-slate-800"></div>
          {:else if stat.value !== null}
            <h3 class="font-serif text-2xl sm:text-3xl font-bold text-[#161e2e] dark:text-slate-100 leading-none">{stat.value}</h3>
          {:else}
            <span class="font-mono text-base font-semibold text-[#8a94a6] dark:text-slate-500">—</span>
          {/if}
        </div>
        <div class="p-3 rounded-lg {stat.color} shrink-0">
          <stat.icon size={20} />
        </div>
      </div>
    {/each}
  </div>

  <!-- Charts Grid -->
  <div class="grid grid-cols-1 lg:grid-cols-3 gap-6">
    <!-- Department Evolution Line Chart -->
    <div class="lg:col-span-2 bg-white p-4 sm:p-6 rounded-xl border border-[#e5e0d8] shadow-2xs flex flex-col dark:bg-[#121827] dark:border-[#1e293b]">
      <div class="mb-4">
        <h3 class="font-serif text-base sm:text-lg font-bold text-[#002d72] dark:text-slate-100 flex items-center gap-2">
          <TrendingUp size={18} class="text-[#0080c9] dark:text-[#8cc8ea] shrink-0" />
          <span>Department Evolution ({yearRangeLabel})</span>
        </h3>
        <p class="font-sans text-xs text-[#525f7f] dark:text-slate-400 mt-1">Course offering volume by top departments or university total.</p>
      </div>
      
      <div class="flex-1 min-h-[290px] sm:min-h-[320px] flex items-center justify-center">
        {#if isRetrying}
          <div class="animate-spin rounded-full h-8 w-8 border-b-2 border-[#002d72] dark:border-[#8cc8ea]"></div>
        {:else if hasEvolutionData && evolutionData}
          {#if chartLoadState === "ready" && EvolutionChartComponent}
            <EvolutionChartComponent {evolutionData} />
          {:else if chartLoadState === "error"}
            <div class="flex flex-col items-center justify-center text-center p-6 space-y-2 text-[#525f7f] dark:text-slate-400">
              <AlertTriangle size={24} class="opacity-40" />
              <p class="text-xs">Failed to load interactive chart renderer.</p>
              <button
                type="button"
                onclick={loadEvolutionChart}
                class="text-xs font-semibold text-[#0080c9] dark:text-[#8cc8ea] hover:underline cursor-pointer"
              >
                Reload Chart
              </button>
            </div>
          {:else}
            <div class="w-full h-[290px] sm:h-[320px] rounded-lg bg-[#f3efe6]/50 dark:bg-slate-800/40 animate-pulse"></div>
          {/if}
        {:else}
          <div class="flex flex-col items-center justify-center text-center p-6 space-y-2 text-[#525f7f] dark:text-slate-400">
            <AlertTriangle size={24} class="opacity-40" />
            <p class="text-xs">Department evolution data unavailable.</p>
            <button
              type="button"
              onclick={handleRetry}
              class="text-xs font-semibold text-[#0080c9] dark:text-[#8cc8ea] hover:underline cursor-pointer"
            >
              Retry
            </button>
          </div>
        {/if}
      </div>
    </div>
    
    <!-- Scheduling Heatmap -->
    <div class="bg-white p-4 sm:p-6 rounded-xl border border-[#e5e0d8] shadow-2xs flex flex-col dark:bg-[#121827] dark:border-[#1e293b]">
      <div class="mb-3">
        <h3 class="font-serif text-base sm:text-lg font-bold text-[#002d72] dark:text-slate-100 flex items-center gap-2">
          <LayoutGrid size={18} class="text-[#0080c9] dark:text-[#8cc8ea] shrink-0" />
          <span>Campus Scheduling Matrix</span>
        </h3>
        <p class="font-sans text-xs text-[#525f7f] dark:text-slate-400 mt-1">Peak lecture hours by weekday and decade.</p>
      </div>
      
      <SchedulingHeatmap
        initialData={heatmapData}
        decades={availableDecades}
        {isRetrying}
        onRetry={handleRetry}
      />
    </div>
  </div>
</div>
