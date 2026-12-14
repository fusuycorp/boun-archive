import { error } from '@sveltejs/kit';
import type { PageLoad } from './$types';
import { API_BASE } from '$lib/config';
import type { InstructorLegacy } from '$lib/types';

// mimodept: career-wide preferred_slots <- /v1/analytics/instructor/{id}/legacy aggregates slots across all terms -> add ?term= support on backend if term-scoped slot histograms are needed
export const load: PageLoad = async ({ params, fetch }) => {
  const id = params.id;
  if (!/^\d+$/.test(id)) {
    error(404, 'Instructor not found');
  }

  let legacyData: InstructorLegacy | null = null;
  let loadError: string | null = null;
  let notFound = false;

  try {
    const res = await fetch(`${API_BASE}/v1/analytics/instructor/${encodeURIComponent(id)}/legacy`);
    if (res.ok) {
      legacyData = await res.json();
    } else if (res.status === 404) {
      notFound = true;
    } else {
      loadError = 'Failed to load instructor data';
    }
  } catch (e) {
    loadError = e instanceof Error ? e.message : 'Failed to load instructor data';
  }

  if (notFound) {
    error(404, 'Instructor not found');
  }

  return {
    instructorId: id,
    legacyData,
    error: loadError
  };
};
