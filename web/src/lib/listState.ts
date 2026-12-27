export type ActivitySortBy = "date" | "distance" | "elevation" | "ability" | "quality";
export type ActivitySortDir = "desc" | "asc";

export interface ActivitiesFilterState {
  subtype: string;
  status: string;
  grade: string;
  keyword: string;
  dateFrom: string;
  dateTo: string;
  minAbility: string;
  maxAbility: string;
  minQuality: string;
  maxQuality: string;
  sortBy: ActivitySortBy;
  sortDir: ActivitySortDir;
  offset: number;
}

export const DEFAULT_ACTIVITIES_FILTERS: ActivitiesFilterState = {
  subtype: "",
  status: "",
  grade: "",
  keyword: "",
  dateFrom: "",
  dateTo: "",
  minAbility: "",
  maxAbility: "",
  minQuality: "",
  maxQuality: "",
  sortBy: "date",
  sortDir: "desc",
  offset: 0,
};

/**
 * Session-scoped in-memory cache so navigating from Activities -> ActivityDetail -> Back
 * preserves filters, search term, sort order, and page offset.
 */
let savedActivitiesFilters: ActivitiesFilterState = { ...DEFAULT_ACTIVITIES_FILTERS };

export function getSavedActivitiesFilters(): ActivitiesFilterState {
  return { ...savedActivitiesFilters };
}

export function setSavedActivitiesFilters(next: ActivitiesFilterState) {
  savedActivitiesFilters = { ...next };
}

export function resetSavedActivitiesFilters(): ActivitiesFilterState {
  savedActivitiesFilters = { ...DEFAULT_ACTIVITIES_FILTERS };
  return getSavedActivitiesFilters();
}
