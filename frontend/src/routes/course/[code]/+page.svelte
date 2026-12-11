<script lang="ts">
  import { onMount, untrack } from "svelte";
  import { page } from "$app/state";
  import {
    Calendar,
    User,
    Clock,
    MapPin,
    Hash,
    BookOpen,
    Info,
    Users,
    Activity,
    Download,
    FileText,
    ExternalLink,
    X,
    Globe
  } from "lucide-svelte";
  import { API_BASE } from "$lib/config";
  import { formatSlotTime, formatUtcTimestamp, sanitizeObikasUrl } from "$lib/utils";
  import { generateCourseJsonLd, serializeJsonLd } from "$lib/semantic";
  import { generateICS, downloadICS } from "$lib/ical";
  import {
    normalizeRoomName,
    normalizeSessionKind,
    SESSION_KIND_META,
    sortSlotsCanonically
  } from "$lib/slots";
  import {
    formatQuotaPresentation,
    type QuotaSnapshot,
    type CourseHistoryItem,
    type CourseCatalogInfo,
    type CourseSyllabusDetail
  } from "$lib/types";
  import type { PageData } from "./$types";

  type SyllabusModalState =
    | { status: "closed" }
    | { status: "loading"; label: string }
    | { status: "ready"; label: string; data: CourseSyllabusDetail }
    | { status: "error"; label: string; message: string };

  type CourseDataOverride = {
    code: string;
    history: CourseHistoryItem[];
    quotas: QuotaSnapshot[];
    catalog: CourseCatalogInfo | null;
    error: string | null;
  };

  let { data }: { data: PageData } = $props();

  let courseCode = $derived(data.courseCode || page.params.code || "");
  let retryOverride = $state<CourseDataOverride | null>(null);
  let langOverride = $state<{ code: string; lang: "en" | "tr" } | null>(null);
  let syllabusModal = $state<SyllabusModalState>({ status: "closed" });
  let syllabusDialog = $state<HTMLDialogElement | null>(null);
  let syllabusAbortController: AbortController | null = null;
  let loading = $state(false);

  const activeOverride = $derived(retryOverride && retryOverride.code === courseCode ? retryOverride : null);
  const history = $derived(activeOverride ? activeOverride.history : (data.history ?? []));
  const quotas = $derived(activeOverride ? activeOverride.quotas : (data.quotas ?? []));
  const catalog = $derived(activeOverride ? activeOverride.catalog : (data.catalog ?? null));
  const error = $derived(activeOverride ? activeOverride.error : (data.error ?? null));
  const hasEnCatalog = $derived(Boolean(catalog?.en_text?.trim()));
  const hasTrCatalog = $derived(Boolean(catalog?.tr_text?.trim()));
  const catalogLang = $derived<"en" | "tr">(
    langOverride &&
      langOverride.code === courseCode &&
      ((langOverride.lang === "en" && hasEnCatalog) || (langOverride.lang === "tr" && hasTrCatalog))
      ? langOverride.lang
      : hasEnCatalog
        ? "en"
        : hasTrCatalog
          ? "tr"
          : "en"
  );

  $effect(() => {
    if (!syllabusDialog) return;
    if (syllabusModal.status !== "closed") {
      if (!syllabusDialog.open) syllabusDialog.showModal();
    } else if (syllabusDialog.open) {
      syllabusDialog.close();
    }
  });

  $effect(() => {
    void courseCode;
    untrack(() => {
      closeSyllabusModal();
    });
  });

  onMount(() => {
    return () => {
      syllabusAbortController?.abort();
      syllabusAbortController = null;
    };
  });

  function safeHttpUrl(raw?: string | null): string | null {
    return sanitizeObikasUrl(raw);
  }

  function closeSyllabusModal() {
    if (syllabusAbortController) {
      syllabusAbortController.abort();
      syllabusAbortController = null;
    }
    syllabusModal = { status: "closed" };
  }

  async function openSyllabusModal(section: CourseHistoryItem) {
    if (syllabusAbortController) syllabusAbortController.abort();
    const controller = new AbortController();
    syllabusAbortController = controller;
    const label = `${courseCode}.${section.section || "01"} (${section.term_id})`;
    syllabusModal = { status: "loading", label };
    try {
      const res = await fetch(`${API_BASE}/v1/courses/${section.id}/syllabus-text`, {
        signal: controller.signal
      });
      if (syllabusAbortController !== controller) return;
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      const detail: CourseSyllabusDetail = await res.json();
      if (syllabusAbortController !== controller) return;
      syllabusModal = { status: "ready", label, data: detail };
    } catch (e) {
      if (syllabusAbortController !== controller) return;
      if (e instanceof Error && e.name === "AbortError") return;
      syllabusModal = {
        status: "error",
        label,
        message: e instanceof Error ? e.message : "Failed to load syllabus text"
      };
    }
  }

  async function fetchCourseData(targetCode?: string) {
    const code = targetCode || courseCode;
    if (!code) return;
    
    loading = true;
    try {
      const encodedCode = encodeURIComponent(code.trim());
      
      const [histRes, quotaRes, catalogRes] = await Promise.allSettled([
        fetch(`${API_BASE}/v1/courses/history/${encodedCode}`),
        fetch(`${API_BASE}/v1/courses/${encodedCode}/quota`),
        fetch(`${API_BASE}/v1/courses/catalog/${encodedCode}`)
      ]);

      let nextHistory: CourseHistoryItem[] = [];
      if (histRes.status === "fulfilled" && histRes.value.ok) {
        nextHistory = await histRes.value.json();
      } else if (histRes.status === "fulfilled" && histRes.value.status === 404) {
        throw new Error("Course history not found");
      } else {
        throw new Error("Failed to fetch course history");
      }

      const nextQuotas: QuotaSnapshot[] =
        quotaRes.status === "fulfilled" && quotaRes.value.ok ? await quotaRes.value.json() : [];
      const nextCatalog: CourseCatalogInfo | null =
        catalogRes.status === "fulfilled" && catalogRes.value.ok ? await catalogRes.value.json() : null;

      retryOverride = {
        code,
        history: nextHistory,
        quotas: nextQuotas,
        catalog: nextCatalog,
        error: null
      };
    } catch (e) {
      retryOverride = {
        code,
        history: [],
        quotas: [],
        catalog: null,
        error: e instanceof Error ? e.message : "An unexpected error occurred"
      };
    } finally {
      loading = false;
    }
  }

  // Group by term
  const groupedHistory = $derived(
    history.reduce((acc: Record<string, CourseHistoryItem[]>, curr) => {
      if (!acc[curr.term_id]) acc[curr.term_id] = [];
      acc[curr.term_id].push(curr);
      return acc;
    }, {})
  );

  const latestInfo = $derived(history.length > 0 ? history[0] : null);
  const hasCatalogContent = $derived(
    Boolean(catalog?.found && (hasEnCatalog || hasTrCatalog || catalog.canonical_text?.trim()))
  );
  const activeCatalogText = $derived(
    catalogLang === "tr"
      ? (catalog?.tr_text?.trim() || catalog?.en_text?.trim() || catalog?.canonical_text?.trim() || "")
      : (catalog?.en_text?.trim() || catalog?.tr_text?.trim() || catalog?.canonical_text?.trim() || "")
  );
  const activeCatalogUrl = $derived(
    safeHttpUrl(catalogLang === "tr" ? (catalog?.tr_url || catalog?.en_url) : (catalog?.en_url || catalog?.tr_url))
  );

  function exportScheduleICS() {
    if (!history || history.length === 0) return;
    const latestTerm = latestInfo?.term_id;
    const latestCourses = history.filter(h => h.term_id === latestTerm);
    const icsString = generateICS(latestCourses.length > 0 ? latestCourses : history, `${courseCode} Schedule`, courseCode);
    downloadICS(icsString, `boun_${courseCode.replace(/\s+/g, '_')}_schedule`);
  }
</script>

<svelte:head>
  <title>{courseCode} {latestInfo?.title ? `- ${latestInfo.title}` : ''} • BOUN Archive</title>
  <meta name="description" content="Academic offering history, instructors, credits, timetable slots, and quota records for {courseCode} ({latestInfo?.title || ''}) at Boğaziçi University." />
  <meta property="og:title" content="{courseCode}: {latestInfo?.title || 'Course Details'} • BOUN Archive" />
  <meta property="og:description" content="Explore course offerings, syllabus credits, instructors, and quota history for {courseCode} at Boğaziçi University." />
  <meta property="og:url" content="https://bountools.com/course/{encodeURIComponent(courseCode || '')}" />
  <meta property="og:type" content="article" />
  <meta name="DC.title" content="{courseCode}: {latestInfo?.title || ''}" />
  <meta name="DC.creator" content="Boğaziçi University" />
  <meta name="DC.identifier" content="https://bountools.com/course/{encodeURIComponent(courseCode || '')}" />
  <meta name="DC.type" content="Course" />
  {@html `<script type="application/ld+json">${serializeJsonLd(generateCourseJsonLd(courseCode || '', history, latestInfo))}<\/script>`}
</svelte:head>

<div class="max-w-6xl mx-auto space-y-6 sm:space-y-8">
  {#if loading}
    <div class="py-20 flex flex-col items-center justify-center space-y-3">
      <div class="animate-spin rounded-full h-8 w-8 border-3 border-[#e5e0d8] border-t-[#002d72] dark:border-slate-800 dark:border-t-[#8cc8ea]"></div>
      <p class="text-[#525f7f] dark:text-slate-400 font-medium text-xs">Retrieving historical records...</p>
    </div>
  {:else if error}
    <div class="bg-white rounded-xl border border-dashed border-red-200 p-12 sm:p-20 flex flex-col items-center justify-center text-center dark:bg-[#121827] dark:border-red-900/30">
      <div class="w-14 h-14 bg-red-50 rounded-full flex items-center justify-center text-red-400 mb-4 dark:bg-red-950/40 dark:text-red-400">
        <Info size={28} />
      </div>
      <h2 class="font-serif text-xl sm:text-2xl font-bold text-[#161e2e] dark:text-slate-200">{error}</h2>
      <p class="text-[#525f7f] dark:text-slate-400 mt-2 max-w-sm text-xs sm:text-sm">We couldn't find any historical data for the course code "{courseCode}".</p>
      <div class="flex flex-wrap justify-center gap-3 mt-6">
        <a href="/search" class="px-6 py-2.5 bg-[#002d72] text-white rounded-lg text-xs font-semibold shadow-2xs hover:bg-[#001b44] transition-colors">Back to Search</a>
        <button onclick={() => fetchCourseData()} class="px-6 py-2.5 bg-white border border-[#e5e0d8] text-[#161e2e] rounded-lg text-xs font-semibold hover:bg-[#f3efe6] dark:bg-slate-800 dark:border-slate-700 dark:text-slate-200 transition-colors cursor-pointer">Retry</button>
      </div>
    </div>
  {:else}
    <!-- Header -->
    <header class="bg-white rounded-xl border border-[#e5e0d8] p-5 sm:p-7 shadow-2xs dark:bg-[#121827] dark:border-[#1e293b]">
      <div class="flex flex-col md:flex-row md:items-center justify-between gap-6">
        <div class="space-y-3">
          <div class="flex items-center space-x-3">
            <span class="px-2.5 py-1 bg-[#002d72] text-white font-mono text-xs font-bold rounded uppercase tracking-wider shadow-2xs dark:bg-[#8cc8ea]/15 dark:text-[#8cc8ea] dark:border dark:border-[#8cc8ea]/30">{courseCode}</span>
            <span class="font-mono text-[10px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-widest">Academic Catalog</span>
          </div>
          <h1 class="font-serif text-2xl sm:text-4xl font-bold text-[#002d72] dark:text-slate-50 leading-tight">{latestInfo?.title}</h1>
          <div class="flex flex-wrap gap-4 sm:gap-6 text-xs font-mono">
             <div class="flex items-center space-x-1.5 text-[#525f7f] dark:text-slate-400">
               <BookOpen size={14} class="text-[#0080c9] dark:text-[#8cc8ea] shrink-0" />
               <span>{latestInfo?.credits ?? '—'} Credits</span>
             </div>
             <div class="flex items-center space-x-1.5 text-[#525f7f] dark:text-slate-400">
               <Hash size={14} class="text-[#0080c9] dark:text-[#8cc8ea] shrink-0" />
               <span>{latestInfo?.ects ?? '—'} ECTS</span>
             </div>
             <div class="flex items-center space-x-1.5 text-[#525f7f] dark:text-slate-400">
               <Calendar size={14} class="text-[#0080c9] dark:text-[#8cc8ea] shrink-0" />
               <span>Offered in {Object.keys(groupedHistory).length} Semesters</span>
             </div>
          </div>
        </div>

        {#if history.length > 0}
          <div class="flex items-center gap-2">
            <button
              onclick={exportScheduleICS}
              class="flex items-center space-x-2 bg-[#faf8f5] dark:bg-[#0a0e1a] border border-[#e5e0d8] dark:border-[#1e293b] text-[#002d72] dark:text-[#8cc8ea] px-4 py-2.5 rounded-lg text-xs font-semibold hover:bg-[#e5e0d8]/50 dark:hover:bg-slate-800 transition-colors shadow-2xs cursor-pointer"
              title="Download RFC 5545 iCalendar file for Google Calendar / Apple Calendar"
            >
              <Download size={14} />
              <span>Export iCal (.ics)</span>
            </button>
          </div>
        {/if}
      </div>
    </header>

    <!-- Official Bilingual Catalog Description -->
    {#if hasCatalogContent}
      <section class="bg-white dark:bg-[#121827] rounded-xl border border-[#e5e0d8] dark:border-[#1e293b] p-5 sm:p-6 shadow-2xs space-y-3">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <div class="flex items-center space-x-2.5">
            <span class="p-2 bg-[#faf8f5] dark:bg-slate-800 text-[#002d72] dark:text-[#8cc8ea] border border-[#e5e0d8] dark:border-slate-700 rounded-lg shrink-0">
              <Globe size={16} />
            </span>
            <div>
              <h2 class="font-serif text-base sm:text-lg font-bold text-[#002d72] dark:text-slate-100 tracking-tight">Official Catalog Description</h2>
              {#if catalog?.updated_at}
                <p class="font-mono text-[10px] text-[#525f7f] dark:text-slate-400">
                  Updated <time datetime={catalog.updated_at} title={catalog.updated_at}>{formatUtcTimestamp(catalog.updated_at)}</time>
                </p>
              {/if}
            </div>
          </div>

          <div class="flex items-center gap-2">
            {#if hasEnCatalog || hasTrCatalog}
              <div class="inline-flex rounded-lg border border-[#e5e0d8] dark:border-[#1e293b] bg-[#faf8f5] dark:bg-[#0a0e1a] p-0.5 font-mono text-[11px] font-bold">
                <button
                  type="button"
                  disabled={!hasEnCatalog}
                  aria-pressed={catalogLang === "en"}
                  onclick={() => (langOverride = { code: courseCode, lang: "en" })}
                  class="px-2.5 py-1 rounded-md transition-colors cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed
                  {catalogLang === 'en' ? 'bg-[#002d72] text-white dark:bg-[#8cc8ea] dark:text-[#0a0e1a]' : 'text-[#525f7f] dark:text-slate-400 hover:text-[#161e2e] dark:hover:text-slate-200'}"
                >
                  EN
                </button>
                <button
                  type="button"
                  disabled={!hasTrCatalog}
                  aria-pressed={catalogLang === "tr"}
                  onclick={() => (langOverride = { code: courseCode, lang: "tr" })}
                  class="px-2.5 py-1 rounded-md transition-colors cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed
                  {catalogLang === 'tr' ? 'bg-[#002d72] text-white dark:bg-[#8cc8ea] dark:text-[#0a0e1a]' : 'text-[#525f7f] dark:text-slate-400 hover:text-[#161e2e] dark:hover:text-slate-200'}"
                >
                  TR
                </button>
              </div>
            {/if}

            {#if activeCatalogUrl}
              <a
                href={activeCatalogUrl}
                target="_blank"
                rel="noopener noreferrer"
                class="inline-flex items-center space-x-1 px-3 py-1.5 rounded-lg border border-[#e5e0d8] dark:border-[#1e293b] text-xs font-mono font-semibold text-[#002d72] dark:text-[#8cc8ea] hover:bg-[#f3efe6] dark:hover:bg-slate-800 transition-colors"
              >
                <span>Catalog Page</span>
                <ExternalLink size={12} />
              </a>
            {/if}
          </div>
        </div>

        <p class="text-xs sm:text-sm text-[#161e2e] dark:text-slate-300 leading-relaxed whitespace-pre-line">
          {activeCatalogText}
        </p>
      </section>
    {/if}

    <!-- Live Quota Section (if available) -->
    {#if quotas.length > 0}
      <section class="bg-white dark:bg-[#121827] rounded-xl border border-[#e5e0d8] dark:border-[#1e293b] p-5 sm:p-6 shadow-2xs space-y-4">
        <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div class="flex items-center space-x-3">
            <span class="p-2 bg-[#002d72] dark:bg-slate-800 text-white dark:text-[#8cc8ea] rounded-lg shadow-2xs shrink-0">
              <Users size={16} />
            </span>
            <div>
              <h2 class="font-serif text-base sm:text-lg font-bold text-[#002d72] dark:text-slate-100 tracking-tight">Live Term Quotas</h2>
              <p class="font-sans text-[11px] sm:text-xs text-[#525f7f] dark:text-slate-400">Current registration portal capacity for {quotas[0].term_id}</p>
            </div>
          </div>
          <div class="flex items-center space-x-1.5 font-mono text-[11px] font-medium text-emerald-800 dark:text-emerald-400 bg-emerald-500/10 border border-emerald-600/20 px-2.5 py-1 rounded-md w-fit">
            <Activity size={12} class="animate-pulse" />
            <span>
              Updated <time datetime={quotas[0].captured_at} title={quotas[0].captured_at}>{formatUtcTimestamp(quotas[0].captured_at)}</time>
            </span>
          </div>
        </div>

        <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3 sm:gap-4">
          {#each quotas as q}
            {@const quotaMeta = formatQuotaPresentation(q)}
            <div class="bg-[#faf8f5] dark:bg-[#0a0e1a] rounded-xl border border-[#e5e0d8] dark:border-[#1e293b] p-4 space-y-3 shadow-2xs">
              <div class="flex items-center justify-between">
                <span class="px-2 py-0.5 bg-[#e5e0d8] dark:bg-slate-800 text-[#161e2e] dark:text-slate-200 font-mono text-xs font-bold rounded">
                  Sec {q.section || '01'}
                </span>
                <span class="font-mono text-[11px] font-semibold px-2 py-0.5 rounded border {
                  quotaMeta.badgeTone === 'emerald'
                    ? 'bg-emerald-500/10 text-emerald-800 border-emerald-600/20 dark:text-emerald-400'
                    : quotaMeta.badgeTone === 'sky'
                    ? 'bg-sky-500/10 text-sky-900 border-sky-600/20 dark:text-sky-300'
                    : quotaMeta.badgeTone === 'amber'
                    ? 'bg-amber-500/10 text-amber-900 border-amber-600/20 dark:text-amber-300'
                    : 'bg-rose-500/10 text-rose-800 border-rose-600/20 dark:text-rose-400'
                }">
                  {quotaMeta.badgeText}
                </span>
              </div>

              {#if q.department}
                <p class="text-xs text-[#525f7f] dark:text-slate-400 font-medium truncate font-mono">Dept: <span class="font-bold text-[#161e2e] dark:text-slate-200">{q.department}</span></p>
              {/if}

              <div class="grid grid-cols-3 gap-1.5 pt-2 border-t border-[#e5e0d8] dark:border-[#1e293b] text-center font-mono">
                <div class="p-1.5 bg-white dark:bg-[#121827] rounded border border-[#e5e0d8] dark:border-[#1e293b]">
                  <span class="block text-[8px] uppercase font-bold text-[#525f7f]">Quota</span>
                  <span class="text-xs sm:text-sm font-bold text-[#161e2e] dark:text-slate-200">{q.quota ?? '—'}</span>
                </div>
                <div class="p-1.5 bg-white dark:bg-[#121827] rounded border border-[#e5e0d8] dark:border-[#1e293b]">
                  <span class="block text-[8px] uppercase font-bold text-[#525f7f]">Current</span>
                  <span class="text-xs sm:text-sm font-bold text-[#161e2e] dark:text-slate-200">{q.current ?? '—'}</span>
                </div>
                <div class="p-1.5 bg-white dark:bg-[#121827] rounded border border-[#e5e0d8] dark:border-[#1e293b]">
                  <span class="block text-[8px] uppercase font-bold text-[#525f7f]">Available</span>
                  <span
                    title={q.is_unlimited ? 'Unlimited quota' : undefined}
                    class="text-xs sm:text-sm font-bold {
                      quotaMeta.availableTone === 'emerald'
                        ? 'text-emerald-800 dark:text-emerald-400'
                        : quotaMeta.availableTone === 'sky'
                        ? 'text-sky-800 dark:text-sky-300'
                        : quotaMeta.availableTone === 'amber'
                        ? 'text-amber-800 dark:text-amber-300'
                        : 'text-[#525f7f]'
                    }"
                  >
                    {quotaMeta.availableText}
                  </span>
                </div>
              </div>

              {#if q.is_consent || q.is_unlimited}
                <div class="flex flex-wrap gap-1.5 pt-1 font-mono text-[9px]">
                  {#if q.is_consent}
                    <span class="px-2 py-0.5 bg-amber-500/10 text-amber-950 dark:bg-amber-400/10 dark:text-amber-300 rounded border border-amber-500/20 font-semibold">Consent Required</span>
                  {/if}
                  {#if q.is_unlimited}
                    <span class="px-2 py-0.5 bg-sky-500/10 text-sky-950 dark:bg-sky-400/10 dark:text-sky-300 rounded border border-sky-500/20 font-semibold">Unlimited</span>
                  {/if}
                </div>
              {/if}
            </div>
          {/each}
        </div>
      </section>
    {/if}

    <!-- History Timeline -->
    <div class="space-y-6 sm:space-y-8">
      {#each Object.keys(groupedHistory) as term}
        <section class="space-y-3">
          <div class="flex items-center space-x-2.5">
            <span class="w-1.5 h-5 bg-[#002d72] dark:bg-[#8cc8ea] rounded-full"></span>
            <h2 class="font-mono text-base font-bold text-[#002d72] dark:text-slate-100 uppercase tracking-wider">{term}</h2>
          </div>

          <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
            {#each groupedHistory[term] as section}
              <article class="bg-white rounded-xl border border-[#e5e0d8] p-4 sm:p-5 shadow-2xs hover:border-[#c5a059] dark:bg-[#121827] dark:border-[#1e293b] dark:hover:border-[#8cc8ea]/40 transition-colors group space-y-3">
                <div class="flex items-center justify-between">
                  <div class="px-2 py-0.5 bg-[#f3efe6] dark:bg-slate-800 text-[#161e2e] dark:text-slate-300 text-[10px] font-mono font-bold rounded uppercase">Section {section.section}</div>
                  <div class="text-[9px] font-mono font-semibold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider">{section.delivery_method || 'Standard'}</div>
                </div>
                
                <div class="space-y-2.5">
                  <div class="flex items-start space-x-2.5">
                    <User size={14} class="text-[#525f7f] mt-0.5 shrink-0" />
                    <div>
                      <p class="font-mono text-[9px] text-[#525f7f] uppercase tracking-wider">Instructor</p>
                      {#if section.instructor_id}
                        <a href="/instructor/{section.instructor_id}" class="text-xs sm:text-sm font-semibold text-[#002d72] dark:text-[#8cc8ea] hover:underline transition-colors block">
                          {section.instructor}
                        </a>
                      {:else if section.instructor && section.instructor !== 'TBA'}
                        <a href="/instructors?q={encodeURIComponent(section.instructor)}" class="text-xs sm:text-sm font-semibold text-[#002d72] dark:text-[#8cc8ea] hover:underline transition-colors block">
                          {section.instructor}
                        </a>
                      {:else}
                        <p class="text-xs sm:text-sm font-semibold text-[#161e2e] dark:text-slate-200">{section.instructor || 'TBA'}</p>
                      {/if}
                    </div>
                  </div>

                  <div class="flex items-start space-x-2.5">
                    <Clock size={14} class="text-[#525f7f] mt-0.5 shrink-0" />
                    <div class="w-full">
                      <p class="font-mono text-[9px] text-[#525f7f] uppercase tracking-wider">Schedule & Room</p>
                      <div class="space-y-1 mt-1 font-mono">
                        {#each sortSlotsCanonically(section.slots ?? [], section.title || latestInfo?.title) as slot, slotIdx (`${slot.day}-${slot.hour}-${slot.session_type ?? slot.title ?? ""}-${slot.room ?? ""}-${slotIdx}`)}
                          {@const kind = normalizeSessionKind(slot.session_type, slot.title, section.title || latestInfo?.title)}
                          {@const kindMeta = SESSION_KIND_META[kind]}
                          {@const roomName = normalizeRoomName(slot.room)}
                          <div class="flex items-center justify-between gap-2 text-xs bg-[#faf8f5] p-1.5 rounded dark:bg-[#0a0e1a] border border-[#e5e0d8] dark:border-[#1e293b]">
                             <div class="flex items-center space-x-1.5 min-w-0">
                                <span class="font-bold text-[#002d72] dark:text-[#8cc8ea] w-5 shrink-0">{slot.day}</span>
                                <time class="text-[#525f7f] dark:text-slate-400 whitespace-nowrap">{formatSlotTime(slot.hour)}</time>
                                <span class="px-1.5 py-0.5 rounded border text-[9px] font-bold uppercase tracking-wider shrink-0 {kindMeta.badgeClass}">
                                  {kindMeta.label}
                                </span>
                             </div>
                             <div
                               class="flex items-center space-x-1 text-[#525f7f] dark:text-slate-300 truncate max-w-[120px] shrink-0"
                               title={roomName ?? "TBA (Room Unassigned)"}
                             >
                                <MapPin size={9} class="shrink-0" />
                                {#if roomName}
                                  <span class="truncate font-semibold">{roomName}</span>
                                {:else}
                                  <span class="italic text-amber-700 dark:text-amber-400 font-medium">TBA</span>
                                {/if}
                             </div>
                          </div>
                        {:else}
                          <div class="inline-flex items-center px-2 py-1 rounded border border-dashed border-[#e5e0d8] dark:border-[#1e293b] bg-[#faf8f5] dark:bg-[#0a0e1a] text-[11px] text-[#525f7f] dark:text-slate-400 italic">
                            Schedule TBA / Not yet announced
                          </div>
                        {/each}
                      </div>
                    </div>
                  </div>
                </div>

                {#if section.has_syllabus || safeHttpUrl(section.syllabus_url) || safeHttpUrl(section.desc_url)}
                  {@const extSyllabusUrl = safeHttpUrl(section.syllabus_url)}
                  {@const extDescUrl = safeHttpUrl(section.desc_url)}
                  <div class="pt-3 border-t border-[#e5e0d8] dark:border-[#1e293b] flex flex-wrap items-center gap-2">
                    {#if section.has_syllabus}
                      <button
                        type="button"
                        onclick={() => openSyllabusModal(section)}
                        class="inline-flex items-center space-x-1.5 px-2.5 py-1 rounded-md bg-[#002d72]/10 text-[#002d72] dark:bg-[#8cc8ea]/15 dark:text-[#8cc8ea] text-[11px] font-mono font-semibold hover:bg-[#002d72]/20 dark:hover:bg-[#8cc8ea]/25 transition-colors cursor-pointer"
                      >
                        <FileText size={12} />
                        <span>Read Syllabus</span>
                      </button>
                    {/if}
                    {#if extSyllabusUrl}
                      <a
                        href={extSyllabusUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        class="inline-flex items-center space-x-1 px-2 py-1 rounded-md border border-[#e5e0d8] dark:border-[#1e293b] text-[11px] font-mono text-[#525f7f] dark:text-slate-300 hover:text-[#002d72] dark:hover:text-[#8cc8ea] transition-colors"
                      >
                        <span>Syllabus Link</span>
                        <ExternalLink size={10} />
                      </a>
                    {/if}
                    {#if extDescUrl}
                      <a
                        href={extDescUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        class="inline-flex items-center space-x-1 px-2 py-1 rounded-md border border-[#e5e0d8] dark:border-[#1e293b] text-[11px] font-mono text-[#525f7f] dark:text-slate-300 hover:text-[#002d72] dark:hover:text-[#8cc8ea] transition-colors"
                      >
                        <span>OBIKAS</span>
                        <ExternalLink size={10} />
                      </a>
                    {/if}
                  </div>
                {/if}
              </article>
            {/each}
          </div>
        </section>
      {/each}
    </div>
  {/if}

  <dialog
    bind:this={syllabusDialog}
    onclose={closeSyllabusModal}
    aria-labelledby="syllabus-dialog-title"
    class="open:flex flex-col m-auto p-0 w-[min(92vw,48rem)] max-h-[85dvh] rounded-2xl bg-white dark:bg-[#121827] border border-[#e5e0d8] dark:border-[#1e293b] shadow-2xl text-inherit backdrop:bg-black/60 backdrop:backdrop-blur-xs"
  >
    <div class="p-4 sm:p-5 border-b border-[#e5e0d8] dark:border-[#1e293b] bg-[#f3efe6]/60 dark:bg-[#0a0e1a] flex items-center justify-between gap-3 shrink-0">
      <div class="flex items-center space-x-2 min-w-0">
        <FileText size={16} class="text-[#002d72] dark:text-[#8cc8ea] shrink-0" />
        <h2 id="syllabus-dialog-title" class="font-mono text-xs sm:text-sm font-bold text-[#002d72] dark:text-slate-100 truncate">
          {syllabusModal.status === "closed" ? "Course Syllabus" : syllabusModal.label}
        </h2>
      </div>
      <button
        type="button"
        onclick={closeSyllabusModal}
        class="p-1.5 text-[#525f7f] hover:text-[#002d72] dark:hover:text-slate-200 rounded-lg cursor-pointer"
        aria-label="Close syllabus dialog"
      >
        <X size={18} />
      </button>
    </div>

    <div class="p-4 sm:p-6 overflow-y-auto flex-1 custom-scrollbar">
      {#if syllabusModal.status === "loading"}
        <div class="py-12 flex flex-col items-center justify-center space-y-3">
          <div class="animate-spin rounded-full h-7 w-7 border-3 border-[#e5e0d8] border-t-[#002d72] dark:border-slate-800 dark:border-t-[#8cc8ea]"></div>
          <p class="text-xs font-mono text-[#525f7f] dark:text-slate-400">Loading syllabus content...</p>
        </div>
      {:else if syllabusModal.status === "error"}
        <p class="text-xs sm:text-sm text-rose-700 dark:text-rose-400 font-medium">{syllabusModal.message}</p>
      {:else if syllabusModal.status === "ready"}
        {@const modalSyllabusUrl = safeHttpUrl(syllabusModal.data.syllabus_url)}
        {@const modalDescUrl = safeHttpUrl(syllabusModal.data.desc_url)}
        <div class="space-y-4">
          {#if modalSyllabusUrl || modalDescUrl}
            <div class="flex flex-wrap gap-2">
              {#if modalSyllabusUrl}
                <a
                  href={modalSyllabusUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  class="inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg bg-[#faf8f5] dark:bg-[#0a0e1a] border border-[#e5e0d8] dark:border-[#1e293b] text-xs font-mono font-semibold text-[#002d72] dark:text-[#8cc8ea] hover:bg-[#f3efe6] dark:hover:bg-slate-800"
                >
                  <span>Open Original Syllabus</span>
                  <ExternalLink size={12} />
                </a>
              {/if}
              {#if modalDescUrl}
                <a
                  href={modalDescUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  class="inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg bg-[#faf8f5] dark:bg-[#0a0e1a] border border-[#e5e0d8] dark:border-[#1e293b] text-xs font-mono font-semibold text-[#002d72] dark:text-[#8cc8ea] hover:bg-[#f3efe6] dark:hover:bg-slate-800"
                >
                  <span>OBIKAS Description</span>
                  <ExternalLink size={12} />
                </a>
              {/if}
            </div>
          {/if}

          <pre class="whitespace-pre-wrap font-sans text-xs sm:text-sm text-[#161e2e] dark:text-slate-300 leading-relaxed">{syllabusModal.data.syllabus_text || "No extracted syllabus text is stored for this offering yet."}</pre>
        </div>
      {/if}
    </div>
  </dialog>
</div>
