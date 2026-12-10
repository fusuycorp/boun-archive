<script lang="ts">
  import { onMount } from "svelte";
  import { Search, Filter, X, Download } from "lucide-svelte";
  import { API_BASE } from "$lib/config";
  import { fetchJsonCached } from "$lib/cache";
  import { exportToCSV } from "$lib/utils";
  import { afterNavigate, goto } from "$app/navigation";
  import { page } from "$app/state";
  import type { SearchCourseHit, FacetDistribution } from "$lib/types";
  import SearchFacetDrawer from "$lib/components/search/SearchFacetDrawer.svelte";
  import SearchResultTable from "$lib/components/search/SearchResultTable.svelte";
  import SearchResultCard from "$lib/components/search/SearchResultCard.svelte";

  let query = $state("");
  let results = $state<SearchCourseHit[]>([]);
  let currentFacets = $state<FacetDistribution>({});
  let globalFacets = $state<FacetDistribution>({});
  let loading = $state(false);
  let totalHits = $state(0);
  let offset = $state(0);
  let limit = $state(20);
  const limitOptions = [10, 20, 50, 100, 200];

  // Sorting
  let sortColumn = $state("");
  let sortDirection = $state<"asc" | "desc">("asc");

  // Filters
  let selectedTerms = $state<string[]>([]);
  let selectedDepts = $state<string[]>([]);
  let onlyWithSyllabus = $state(false);
  let activeFilterCount = $derived(selectedTerms.length + selectedDepts.length + (onlyWithSyllabus ? 1 : 0));
  let deptSearch = $state("");
  let isFilterDrawerOpen = $state(false);
  let filterDialog = $state<HTMLDialogElement | null>(null);

  let searchAbortController: AbortController | null = null;
  let debounceTimer: ReturnType<typeof setTimeout> | undefined;
  let searchError = $state<string | null>(null);
  let mounted = false;

  $effect(() => {
    if (!filterDialog) return;
    if (isFilterDrawerOpen) {
      if (!filterDialog.open) filterDialog.showModal();
    } else if (filterDialog.open) {
      filterDialog.close();
    }
  });

  async function fetchGlobalFacets() {
    try {
      const data = await fetchJsonCached<FacetDistribution>(`${API_BASE}/v1/facets`);
      if (data) {
        globalFacets = data;
      }
    } catch (e) {
      console.error("Failed to fetch facets", e);
    }
  }

  function updateURL() {
    if (!mounted) return;
    const params = new URLSearchParams();
    if (query) params.set("q", query);
    if (offset > 0) params.set("offset", offset.toString());
    if (limit !== 20) params.set("limit", limit.toString());
    if (sortColumn) {
      params.set("sort_by", sortColumn);
      params.set("sort_order", sortDirection);
    }
    selectedTerms.forEach(t => params.append("term", t));
    selectedDepts.forEach(d => params.append("dept", d));
    if (onlyWithSyllabus) params.set("has_syllabus", "1");
    
    const newUrl = `${window.location.pathname}?${params.toString()}`;
    goto(newUrl, { replaceState: true, keepFocus: true, noScroll: true });
  }

  function syncStateFromUrl(url: URL) {
    const urlParams = url.searchParams;
    query = urlParams.get("q") || "";
    const parsedOffset = Number.parseInt(urlParams.get("offset") || "0", 10);
    const parsedLimit = Number.parseInt(urlParams.get("limit") || "20", 10);
    offset = Number.isFinite(parsedOffset) && parsedOffset >= 0 ? Math.min(parsedOffset, 10000) : 0;
    limit = Number.isFinite(parsedLimit) && parsedLimit >= 1 && parsedLimit <= 200 ? parsedLimit : 20;
    sortColumn = urlParams.get("sort_by") || "";
    const rawSortOrder = urlParams.get("sort_order");
    sortDirection = rawSortOrder === "desc" ? "desc" : "asc";
    selectedTerms = urlParams.getAll("term");
    selectedDepts = urlParams.getAll("dept");
    const rawHasSyllabus = urlParams.get("has_syllabus");
    onlyWithSyllabus = rawHasSyllabus === "1" || rawHasSyllabus === "true";
  }

  async function performSearch(resetOffset = true, syncUrl = true) {
    if (!mounted) return;
    clearTimeout(debounceTimer);
    debounceTimer = undefined;
    if (searchAbortController) {
      searchAbortController.abort();
    }
    const controller = new AbortController();
    searchAbortController = controller;

    loading = true;
    searchError = null;
    if (resetOffset) offset = 0;

    if (syncUrl) updateURL();

    try {
      const params = new URLSearchParams();
      params.append("q", query);
      params.append("limit", limit.toString());
      params.append("offset", offset.toString());
      
      if (sortColumn) {
        params.append("sort_by", sortColumn);
        params.append("sort_order", sortDirection);
      }
      
      selectedTerms.forEach(t => params.append("term", t));
      selectedDepts.forEach(d => params.append("dept", d));
      if (onlyWithSyllabus) params.append("has_syllabus", "true");

      const response = await fetch(`${API_BASE}/v1/search?${params.toString()}`, {
        signal: controller.signal
      });
      if (!mounted || searchAbortController !== controller) return;
      if (response.ok) {
        const data = await response.json();
        if (!mounted || searchAbortController !== controller) return;
        results = data.hits || [];
        currentFacets = data.facetDistribution || {};
        totalHits = data.totalHits ?? data.estimatedTotalHits ?? 0;
        const isUnfiltered =
          selectedTerms.length === 0 && selectedDepts.length === 0 && !onlyWithSyllabus && !query.trim();
        if (isUnfiltered && (!globalFacets?.term || Object.keys(globalFacets.term).length === 0) && data.facetDistribution) {
          globalFacets = data.facetDistribution;
        }
      } else {
        searchError = `Search request failed (HTTP ${response.status})`;
        results = [];
        totalHits = 0;
      }
    } catch (e) {
      if (e instanceof Error && e.name === 'AbortError') return;
      console.error("Search failed", e);
      if (mounted && searchAbortController === controller) {
        searchError = e instanceof Error ? e.message : "Failed to complete search request.";
      }
    } finally {
      if (mounted && searchAbortController === controller && !controller.signal.aborted) {
        loading = false;
      }
    }
  }

  function handlePageChange(newOffset: number) {
    offset = newOffset;
    performSearch(false);
    const behavior = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
    window.scrollTo({ top: 0, behavior });
  }

  function handleLimitChange(newLimit: number) {
    limit = newLimit;
    performSearch(true);
  }

  function handleSort(column: string) {
    if (sortColumn === column) {
      sortDirection = sortDirection === "asc" ? "desc" : "asc";
    } else {
      sortColumn = column;
      sortDirection = "asc";
    }
    performSearch(true);
  }

  function toggleTerm(term: string) {
    if (selectedTerms.includes(term)) {
      selectedTerms = selectedTerms.filter(t => t !== term);
    } else {
      selectedTerms = [...selectedTerms, term];
    }
    performSearch(true);
  }

  function toggleDept(dept: string) {
    if (selectedDepts.includes(dept)) {
      selectedDepts = selectedDepts.filter(d => d !== dept);
    } else {
      selectedDepts = [...selectedDepts, dept];
    }
    performSearch(true);
  }

  function toggleOnlyWithSyllabus() {
    onlyWithSyllabus = !onlyWithSyllabus;
    performSearch(true);
  }

  function clearFilters() {
    selectedTerms = [];
    selectedDepts = [];
    onlyWithSyllabus = false;
    query = "";
    sortColumn = "";
    sortDirection = "asc";
    performSearch(true);
  }

  function handleExport() {
    if (results.length === 0) return;
    
    const exportData = results.map(r => ({
      course_code: r.course_code,
      section: r.section,
      title: r.title,
      department: r.department,
      instructor: r.instructor,
      credits: r.credits,
      ects: r.ects,
      term: r.term,
      delivery_method: r.delivery_method
    }));
    
    exportToCSV(exportData, `boun_courses_search_${new Date().toISOString().split('T')[0]}`);
  }

  function handleInput() {
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => performSearch(true), 300);
  }

  afterNavigate(({ type, to }) => {
    if (!mounted || !to || type === "enter" || type === "goto") return;
    syncStateFromUrl(to.url);
    performSearch(false, false);
  });

  onMount(() => {
    mounted = true;
    fetchGlobalFacets();
    syncStateFromUrl(page.url);
    performSearch(false, false);

    const desktopMql = window.matchMedia("(min-width: 1024px)");
    const onDesktopBreakpoint = (e: MediaQueryListEvent) => {
      if (e.matches) isFilterDrawerOpen = false;
    };
    if (desktopMql.matches) isFilterDrawerOpen = false;
    desktopMql.addEventListener("change", onDesktopBreakpoint);

    return () => {
      mounted = false;
      clearTimeout(debounceTimer);
      desktopMql.removeEventListener("change", onDesktopBreakpoint);
      searchAbortController?.abort();
    };
  });
</script>

<svelte:head>
  <title>{query ? `"${query}" - Course Search` : 'Search Academic Courses'} • BOUN Archive</title>
  <meta name="description" content="Search Boğaziçi University courses by course code, title, instructor, department, or term with instant faceting and filters." />
  <meta property="og:title" content="Course Search & Archive • BOUN Archive" />
  <meta property="og:description" content="Search Boğaziçi University courses by code, title, instructor, and department." />
  <meta property="og:type" content="website" />
  <meta property="og:url" content="https://bountools.com/search" />
</svelte:head>

<div class="space-y-6">
  <!-- Live Polite Search/Sort Announcement -->
  <div class="sr-only" role="status" aria-live="polite">
    {#if !loading}
      {totalHits.toLocaleString()} results{sortColumn ? `, sorted by ${sortColumn} ${sortDirection}` : ""}
    {/if}
  </div>

  <!-- Native Mobile Filter Dialog -->
  <dialog
    bind:this={filterDialog}
    aria-label="Search Filters"
    onclose={() => (isFilterDrawerOpen = false)}
    onclick={(e) => {
      if (e.target === e.currentTarget) e.currentTarget.close();
    }}
    class="lg:hidden open:flex flex-col ml-auto mr-0 my-0 p-0 h-dvh max-h-none w-80 max-w-[85vw] bg-white dark:bg-[#121827] border-l border-[#e5e0d8] dark:border-[#1e293b] shadow-2xl text-inherit backdrop:bg-black/60 backdrop:backdrop-blur-xs"
  >
    <div class="flex flex-col h-full w-full overflow-hidden">
      <div class="p-4 border-b border-[#e5e0d8] dark:border-[#1e293b] flex items-center justify-between bg-[#f3efe6]/60 dark:bg-[#0a0e1a] shrink-0">
        <div class="flex items-center space-x-2 text-[#161e2e] dark:text-slate-200 font-semibold text-sm">
          <Filter size={16} class="text-[#0080c9] dark:text-[#8cc8ea]" />
          <span>Filters</span>
          {#if activeFilterCount > 0}
            <span class="px-2 py-0.5 bg-[#002d72] text-white dark:bg-[#8cc8ea] dark:text-[#0a0e1a] rounded-full font-mono text-xs font-bold">
              {activeFilterCount}
            </span>
          {/if}
        </div>
        <button 
          type="button"
          onclick={() => (isFilterDrawerOpen = false)}
          class="p-1.5 text-[#525f7f] hover:text-[#002d72] dark:hover:text-slate-200 rounded-lg cursor-pointer"
          aria-label="Close filters"
        >
          <X size={19} />
        </button>
      </div>

      <div class="p-4 space-y-6 flex-1 overflow-y-auto custom-scrollbar">
        <SearchFacetDrawer 
          {globalFacets}
          {currentFacets}
          {selectedTerms}
          {selectedDepts}
          {onlyWithSyllabus}
          {deptSearch}
          onToggleTerm={toggleTerm}
          onToggleDept={toggleDept}
          onToggleOnlyWithSyllabus={toggleOnlyWithSyllabus}
          onDeptSearchChange={(val) => deptSearch = val}
        />
      </div>

      <div class="p-4 border-t border-[#e5e0d8] dark:border-[#1e293b] bg-[#f3efe6]/60 dark:bg-[#0a0e1a] flex space-x-2 shrink-0">
        <button 
          type="button"
          onclick={clearFilters}
          class="flex-1 py-2.5 bg-[#e5e0d8] dark:bg-slate-800 text-[#161e2e] dark:text-slate-300 text-xs font-semibold rounded-lg hover:bg-[#d8d2c7] dark:hover:bg-slate-700 transition-colors cursor-pointer"
        >
          Clear
        </button>
        <button 
          type="button"
          onclick={() => (isFilterDrawerOpen = false)}
          class="flex-1 py-2.5 bg-[#002d72] text-white text-xs font-semibold rounded-lg hover:bg-[#001b44] transition-colors shadow-2xs cursor-pointer"
        >
          Apply Filters
        </button>
      </div>
    </div>
  </dialog>

  <!-- Header & Actions -->
  <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
    <div>
      <h1 class="font-serif text-2xl sm:text-3xl font-bold text-[#002d72] dark:text-slate-50 tracking-tight">Course Search</h1>
      <p class="font-sans text-xs sm:text-sm text-[#525f7f] mt-1 dark:text-slate-400">Search over 140,000 course records with multi-dimensional facets.</p>
    </div>

    <div class="flex flex-wrap items-center gap-2 sm:gap-3">
       <!-- Mobile Filter Toggle Button -->
       <button 
         type="button"
         onclick={() => (isFilterDrawerOpen = true)}
         aria-expanded={isFilterDrawerOpen}
         class="lg:hidden flex items-center space-x-1.5 bg-white dark:bg-[#121827] border border-[#e5e0d8] dark:border-[#1e293b] text-[#161e2e] dark:text-slate-300 px-3 py-1.5 rounded-lg text-xs font-semibold shadow-2xs hover:border-[#c5a059] transition-colors cursor-pointer"
       >
         <Filter size={14} class="text-[#0080c9] dark:text-[#8cc8ea]" />
         <span>Filters</span>
         {#if activeFilterCount > 0}
           <span class="px-1.5 py-0.2 bg-[#002d72] text-white dark:bg-[#8cc8ea] dark:text-[#0a0e1a] rounded-full font-mono text-[10px] font-bold leading-none">
             {activeFilterCount}
           </span>
         {/if}
       </button>

       {#if activeFilterCount > 0 || query || sortColumn}
          <button 
            onclick={clearFilters}
            class="text-xs font-semibold text-[#525f7f] dark:text-slate-300 hover:text-[#002d72] dark:hover:text-white flex items-center space-x-1 bg-[#e5e0d8] dark:bg-slate-800 px-3 py-1.5 rounded-lg transition-colors cursor-pointer"
          >
            <X size={13} />
            <span>Clear</span>
          </button>
       {/if}

       <div class="flex items-center space-x-1.5 text-xs font-medium bg-white px-3 py-1.5 rounded-lg border border-[#e5e0d8] dark:bg-[#121827] dark:border-[#1e293b] text-[#525f7f] dark:text-slate-400 shadow-2xs">
         <span class="font-mono font-bold text-[#002d72] dark:text-slate-100">{totalHits.toLocaleString()}</span> 
         <span class="text-[11px] text-[#525f7f] dark:text-slate-400">results</span>
       </div>
       
       <div class="flex items-center space-x-1.5 bg-white px-2.5 py-1.5 rounded-lg border border-[#e5e0d8] dark:bg-[#121827] dark:border-[#1e293b] shadow-2xs">
         <span class="text-[9px] font-mono font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider">Show</span>
         <select 
          value={limit} 
          onchange={(e) => handleLimitChange(Number(e.currentTarget.value))}
          class="bg-transparent text-xs font-semibold text-[#161e2e] dark:text-slate-300 outline-none border-none focus:ring-0 cursor-pointer font-mono"
         >
           {#each limitOptions as option}
             <option value={option}>{option}</option>
           {/each}
         </select>
       </div>

       <button 
          onclick={handleExport}
          disabled={results.length === 0}
          class="flex items-center space-x-1.5 bg-[#002d72] text-white px-3 sm:px-4 py-1.5 rounded-lg text-xs font-semibold hover:bg-[#001b44] transition-colors shadow-2xs disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer"
       >
         <Download size={13} />
         <span class="hidden xs:inline">Export</span>
         <span class="xs:hidden">CSV</span>
       </button>
    </div>
  </div>

  <div class="grid grid-cols-1 lg:grid-cols-4 gap-6 lg:gap-8">
    <!-- Desktop Sidebar Filters -->
    <aside class="hidden lg:block space-y-6">
      <div class="bg-white rounded-xl border border-[#e5e0d8] shadow-2xs overflow-hidden sticky top-24 dark:bg-[#121827] dark:border-[#1e293b]">
        <div class="p-4 border-b border-[#e5e0d8] bg-[#f3efe6]/60 flex items-center justify-between dark:border-[#1e293b] dark:bg-[#0a0e1a]">
          <div class="flex items-center space-x-2 text-[#002d72] dark:text-slate-200 font-semibold text-sm">
            <Filter size={16} class="text-[#0080c9] dark:text-[#8cc8ea]" />
            <span>Refine Search</span>
          </div>
        </div>

        <div class="p-5 space-y-7 max-h-[calc(100vh-200px)] overflow-y-auto custom-scrollbar">
          <SearchFacetDrawer 
            {globalFacets}
            {currentFacets}
            {selectedTerms}
            {selectedDepts}
            {onlyWithSyllabus}
            {deptSearch}
            onToggleTerm={toggleTerm}
            onToggleDept={toggleDept}
            onToggleOnlyWithSyllabus={toggleOnlyWithSyllabus}
            onDeptSearchChange={(val) => deptSearch = val}
          />
        </div>
      </div>
    </aside>

    <!-- Search Results -->
    <div class="lg:col-span-3 space-y-5">
      <div class="relative group">
        <Search class="absolute left-4 top-1/2 -translate-y-1/2 text-[#525f7f] group-focus-within:text-[#002d72] dark:group-focus-within:text-[#8cc8ea] transition-colors" size={18} />
        <input
          type="text"
          bind:value={query}
          oninput={handleInput}
          placeholder="Search courses, instructors, or syllabus topics..."
          class="w-full pl-11 pr-4 py-3.5 bg-white border border-[#e5e0d8] rounded-xl shadow-2xs outline-none focus:ring-2 focus:ring-[#002d72]/20 focus:border-[#002d72] text-sm sm:text-base transition-all dark:bg-[#121827] dark:border-[#1e293b] dark:text-white dark:focus:border-[#8cc8ea] dark:focus:ring-[#8cc8ea]/20"
        />
      </div>

      {#if loading}
        <div class="flex flex-col items-center justify-center py-20 space-y-3">
          <div class="animate-spin rounded-full h-8 w-8 border-3 border-[#e5e0d8] border-t-[#002d72] dark:border-slate-800 dark:border-t-[#8cc8ea]"></div>
          <p class="text-[#525f7f] dark:text-slate-400 font-medium text-xs">Querying archive corpus...</p>
        </div>
      {:else if searchError}
        <div role="alert" class="bg-white p-12 rounded-xl border border-rose-200 text-center space-y-3 dark:bg-[#121827] dark:border-rose-900/60">
          <h3 class="font-serif text-base font-bold text-rose-700 dark:text-rose-400">Search unavailable</h3>
          <p class="text-[#525f7f] dark:text-slate-400 text-xs">{searchError}</p>
          <button
            type="button"
            onclick={() => performSearch(false)}
            class="inline-flex items-center px-4 py-2 rounded-lg bg-[#002d72] text-white text-xs font-semibold hover:bg-[#001b44] cursor-pointer"
          >
            Retry
          </button>
        </div>
      {:else}
        <!-- Mobile Cards List View (Visible on < sm) -->
        <div class="block sm:hidden space-y-3">
          {#each results as course (course.id)}
            <SearchResultCard {course} />
          {:else}
            <div class="bg-white p-12 rounded-xl border border-[#e5e0d8] text-center dark:bg-[#121827] dark:border-[#1e293b]">
              <div class="w-10 h-10 bg-[#f3efe6] rounded-full flex items-center justify-center text-[#525f7f] mx-auto mb-3 dark:bg-slate-800 dark:text-slate-400">
                <Search size={20} />
              </div>
              <h3 class="font-serif text-base font-bold text-[#161e2e] dark:text-slate-200">No matching records found</h3>
              <p class="text-[#525f7f] dark:text-slate-400 text-xs mt-1">Try adjusting query keywords or broadening active filters.</p>
            </div>
          {/each}
        </div>

        <!-- Desktop Table View (Visible on >= sm) -->
        <div class="hidden sm:block">
          {#if results.length > 0}
            <SearchResultTable 
              {results}
              {sortColumn}
              {sortDirection}
              onSort={handleSort}
            />
          {:else}
            <div class="bg-white p-20 rounded-xl border border-[#e5e0d8] text-center dark:bg-[#121827] dark:border-[#1e293b]">
              <div class="w-12 h-12 bg-[#f3efe6] rounded-full flex items-center justify-center text-[#525f7f] mb-3 dark:bg-slate-800 dark:text-slate-400 mx-auto">
                <Search size={24} />
              </div>
              <h3 class="font-serif text-lg font-bold text-[#161e2e] dark:text-slate-200">No courses match your query</h3>
              <p class="text-[#525f7f] dark:text-slate-400 text-xs mt-1">Refine your search keywords or toggle term/department filters.</p>
            </div>
          {/if}
        </div>

        <!-- Pagination UI -->
        {#if totalHits > limit}
          <div class="flex flex-col sm:flex-row items-center justify-between gap-4 pt-4 sm:pt-6">
            <div class="text-xs text-[#525f7f] dark:text-slate-400 text-center sm:text-left font-mono">
              Showing <span class="font-bold text-[#161e2e] dark:text-slate-200">{offset + 1}</span> to 
              <span class="font-bold text-[#161e2e] dark:text-slate-200">{Math.min(offset + limit, totalHits)}</span> of 
              <span class="font-bold text-[#161e2e] dark:text-slate-200">{totalHits.toLocaleString()}</span>
            </div>
            <div class="flex space-x-2 w-full sm:w-auto justify-center">
              <button 
                onclick={() => handlePageChange(Math.max(0, offset - limit))}
                disabled={offset === 0}
                class="flex-1 sm:flex-none px-4 py-2 bg-white border border-[#e5e0d8] rounded-lg text-xs font-semibold text-[#161e2e] hover:bg-[#f3efe6] hover:text-[#002d72] disabled:opacity-40 disabled:cursor-not-allowed transition-colors dark:bg-[#121827] dark:border-[#1e293b] dark:text-slate-300 dark:hover:bg-slate-800 shadow-2xs cursor-pointer"
              >
                Previous
              </button>
              <button 
                onclick={() => handlePageChange(offset + limit)}
                disabled={offset + limit >= Math.min(totalHits, 10000)}
                class="flex-1 sm:flex-none px-4 py-2 bg-white border border-[#e5e0d8] rounded-lg text-xs font-semibold text-[#161e2e] hover:bg-[#f3efe6] hover:text-[#002d72] disabled:opacity-40 disabled:cursor-not-allowed transition-colors dark:bg-[#121827] dark:border-[#1e293b] dark:text-slate-300 dark:hover:bg-slate-800 shadow-2xs cursor-pointer"
              >
                Next
              </button>
            </div>
          </div>
        {/if}
      {/if}
    </div>
  </div>
</div>
