<script lang="ts">
  import { ArrowRight, ArrowUpDown } from "lucide-svelte";
  import type { DepartmentUniqueCourse } from "$lib/types";

  interface Props {
    courses: DepartmentUniqueCourse[];
    sortColumn: keyof DepartmentUniqueCourse | "latest_term";
    sortDirection: "asc" | "desc";
    onSort: (col: keyof DepartmentUniqueCourse | "latest_term") => void;
    activeTerm?: string;
  }

  let { courses, sortColumn, sortDirection, onSort, activeTerm = "" }: Props = $props();

  function getUniqueTerms(terms: string[]): string[] {
    const seen = new Set<string>();
    const out: string[] = [];
    for (const raw of terms) {
      const clean = raw.trim();
      if (!clean || seen.has(clean)) continue;
      seen.add(clean);
      out.push(clean);
    }
    return out;
  }

  function getDisplayedTerms(terms: string[], selected: string): string[] {
    const unique = Array.from(new Set(terms.map((t) => t.trim()).filter(Boolean)));
    const cleanSelected = selected.trim();
    if (!cleanSelected || !unique.includes(cleanSelected)) return unique.slice(0, 3);
    return [cleanSelected, ...unique.filter((t) => t !== cleanSelected)].slice(0, 3);
  }
</script>

{#if courses.length === 0}
  <div class="p-10 text-center text-xs font-sans text-[#525f7f] dark:text-slate-400">
    {activeTerm ? `No courses offered in ${activeTerm}.` : "No historical courses found."}
  </div>
{:else}
<!-- Mobile Course Cards (< sm) -->
<div class="block sm:hidden divide-y divide-[#e5e0d8] dark:divide-[#1e293b]">
  {#each courses as course (course.course_code)}
    {@const uniqueTerms = getUniqueTerms(course.terms)}
    <div class="deferred-table-row p-4 space-y-2">
      <div class="flex items-start justify-between gap-2">
        <div>
          <span class="font-mono text-sm font-bold text-[#002d72] dark:text-slate-100">{course.course_code}</span>
          <h4 class="font-serif text-sm font-bold text-[#161e2e] dark:text-slate-100 mt-0.5">{course.title}</h4>
        </div>
        <span class="text-[10px] font-semibold px-2 py-0.5 bg-[#f3efe6] dark:bg-slate-800 text-[#161e2e] dark:text-slate-300 rounded font-mono shrink-0">
          {course.latest_term}
        </span>
      </div>

      <div class="flex flex-wrap gap-1 pt-1">
        {#each getDisplayedTerms(uniqueTerms, activeTerm) as term (term)}
          <span class="px-1.5 py-0.5 text-[9px] font-mono rounded border {activeTerm && term === activeTerm ? 'bg-[#002d72] text-white border-[#002d72] font-bold dark:bg-[#8cc8ea] dark:text-[#0a0e1a] dark:border-[#8cc8ea]' : 'bg-[#faf8f5] text-[#161e2e] font-medium border-[#e5e0d8] dark:bg-[#0a0e1a] dark:text-slate-400 dark:border-[#1e293b]'}">{term}</span>
        {/each}
        {#if uniqueTerms.length > 3}
          <span class="px-1.5 py-0.5 bg-[#c5a059]/15 text-[#9a7632] text-[9px] font-mono font-bold rounded dark:bg-[#c5a059]/20 dark:text-[#e5a823] border border-[#c5a059]/30">+{uniqueTerms.length - 3} MORE</span>
        {/if}
      </div>

      <div class="pt-2 text-right">
        <a href="/course/{encodeURIComponent(course.course_code)}" class="inline-flex items-center space-x-1 text-xs font-semibold text-[#002d72] dark:text-[#8cc8ea] hover:underline">
          <span>View History</span> <ArrowRight size={13} />
        </a>
      </div>
    </div>
  {/each}
</div>

<!-- Desktop Course Table (>= sm) -->
<div class="hidden sm:block overflow-x-auto" role="region" aria-labelledby="dept-courses-caption">
  <table class="w-full text-left border-collapse">
    <caption id="dept-courses-caption" class="sr-only">Department course offerings history</caption>
    <thead>
      <tr class="bg-[#f3efe6]/60 dark:bg-[#0a0e1a] border-b border-[#e5e0d8] dark:border-[#1e293b]">
        <th
          scope="col"
          aria-sort={sortColumn === 'course_code' ? (sortDirection === 'asc' ? 'ascending' : 'descending') : undefined}
          class="p-0"
        >
          <button type="button" onclick={() => onSort('course_code')} class="w-full p-4 flex items-center space-x-1 font-mono text-[10px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider hover:text-[#002d72] dark:hover:text-slate-200 transition-colors cursor-pointer">
            <span>Code</span>
            <span aria-hidden="true">
              {#if sortColumn === 'course_code'}{sortDirection === 'asc' ? '↑' : '↓'}{:else}<ArrowUpDown size={10} />{/if}
            </span>
          </button>
        </th>
        <th
          scope="col"
          aria-sort={sortColumn === 'title' ? (sortDirection === 'asc' ? 'ascending' : 'descending') : undefined}
          class="p-0"
        >
          <button type="button" onclick={() => onSort('title')} class="w-full p-4 flex items-center space-x-1 font-mono text-[10px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider hover:text-[#002d72] dark:hover:text-slate-200 transition-colors cursor-pointer">
            <span>Title</span>
            <span aria-hidden="true">
              {#if sortColumn === 'title'}{sortDirection === 'asc' ? '↑' : '↓'}{:else}<ArrowUpDown size={10} />{/if}
            </span>
          </button>
        </th>
        <th
          scope="col"
          aria-sort={sortColumn === 'latest_term' ? (sortDirection === 'asc' ? 'ascending' : 'descending') : undefined}
          class="p-0"
        >
          <button type="button" onclick={() => onSort('latest_term')} class="w-full p-4 flex items-center space-x-1 font-mono text-[10px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider hover:text-[#002d72] dark:hover:text-slate-200 transition-colors cursor-pointer">
            <span>Latest Term</span>
            <span aria-hidden="true">
              {#if sortColumn === 'latest_term'}{sortDirection === 'asc' ? '↑' : '↓'}{:else}<ArrowUpDown size={10} />{/if}
            </span>
          </button>
        </th>
        <th scope="col" class="p-4 font-mono text-[10px] font-bold text-[#525f7f] dark:text-slate-400 uppercase tracking-wider">Active Semesters</th>
        <th scope="col" class="p-4"><span class="sr-only">History</span></th>
      </tr>
    </thead>
    <tbody class="divide-y divide-[#e5e0d8] dark:divide-[#1e293b]">
      {#each courses as course (course.course_code)}
        {@const uniqueTerms = getUniqueTerms(course.terms)}
        <tr class="deferred-table-row hover:bg-[#f3efe6]/50 dark:hover:bg-slate-800/50 transition-colors group">
          <td class="p-4 whitespace-nowrap"><span class="font-mono text-sm font-bold text-[#002d72] dark:text-slate-100">{course.course_code}</span></td>
          <td class="p-4"><span class="font-serif text-sm font-medium text-[#161e2e] dark:text-slate-200">{course.title}</span></td>
          <td class="p-4 whitespace-nowrap"><span class="font-mono text-xs font-medium text-[#525f7f] dark:text-slate-400">{course.latest_term}</span></td>
          <td class="p-4">
            <div class="flex flex-wrap gap-1">
              {#each getDisplayedTerms(uniqueTerms, activeTerm) as term (term)}
                <span class="px-1.5 py-0.5 text-[9px] font-mono rounded border {activeTerm && term === activeTerm ? 'bg-[#002d72] text-white border-[#002d72] font-bold dark:bg-[#8cc8ea] dark:text-[#0a0e1a] dark:border-[#8cc8ea]' : 'bg-[#faf8f5] text-[#161e2e] font-medium border-[#e5e0d8] dark:bg-[#0a0e1a] dark:text-slate-400 dark:border-[#1e293b]'}">{term}</span>
              {/each}
              {#if uniqueTerms.length > 3}
                <span class="px-1.5 py-0.5 bg-[#c5a059]/15 text-[#9a7632] text-[9px] font-mono font-bold rounded dark:bg-[#c5a059]/20 dark:text-[#e5a823] border border-[#c5a059]/30">+{uniqueTerms.length - 3} MORE</span>
              {/if}
            </div>
          </td>
          <td class="p-4 text-right">
            <a href="/course/{encodeURIComponent(course.course_code)}" class="inline-flex items-center space-x-1.5 text-xs font-semibold text-[#525f7f] hover:text-[#002d72] dark:hover:text-[#8cc8ea] transition-colors">
              <span>History</span> <ArrowRight size={13} />
            </a>
          </td>
        </tr>
      {/each}
    </tbody>
  </table>
</div>
{/if}
