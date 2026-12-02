import type {
  LanguageFilter,
  LanguageStatus,
  RemoteScope,
  WorkplaceFilter,
} from "./job-discovery";

export interface JobSearchParams {
  query?: string;
  countryCode?: string;
  countryCodes?: string[];
  city?: string;
  region?: string;
  language?: LanguageFilter;
  languages?: string[];
  languageStatus?: LanguageStatus;
  employmentType?: string;
  workplaceType?: WorkplaceFilter;
  workplaceTypes?: WorkplaceFilter[];
  remoteScope?: RemoteScope;
  category?: string;
  categories?: string[];
  experienceLevel?: string;
  hasSalary?: boolean;
  visaSponsorship?: boolean;
  relocationAssistance?: boolean;
  educationRequirement?: string;
  experienceRequirement?: string;
  postedAfter?: string;
  postedBefore?: string;
  sort?: "newest" | "posted";
  page?: number;
  pageSize?: number;
}

export function buildJobSearchParams({
  query,
  countryCode,
  countryCodes,
  city,
  region,
  language,
  languages,
  languageStatus,
  employmentType,
  workplaceType,
  workplaceTypes,
  remoteScope,
  category,
  categories,
  experienceLevel,
  hasSalary,
  visaSponsorship,
  relocationAssistance,
  educationRequirement,
  experienceRequirement,
  postedAfter,
  postedBefore,
  sort = "posted",
  page = 1,
  pageSize = 25,
}: JobSearchParams = {}): URLSearchParams {
  const params = new URLSearchParams({
    status: "active",
    sort,
    page: String(page),
    page_size: String(pageSize),
  });
  if (query?.trim()) params.set("q", query.trim());
  if (countryCode?.trim()) params.set("country_code", countryCode.trim());
  for (const code of countryCodes ?? []) {
    if (code.trim()) params.append("country_codes", code.trim());
  }
  if (city?.trim()) params.set("city", city.trim());
  if (region?.trim()) params.set("region", region.trim());
  if (language) params.set("language", language);
  for (const item of languages ?? []) {
    if (item.trim()) params.append("languages", item.trim());
  }
  if ((languages?.length ?? 0) > 0 || (languageStatus ?? "any") !== "any") {
    params.set("language_status", languageStatus ?? "any");
  }
  if (employmentType?.trim()) {
    params.set("employment_type", employmentType.trim());
  }
  if (workplaceType) params.set("workplace_type", workplaceType);
  for (const item of workplaceTypes ?? []) {
    params.append("workplace_types", item);
  }
  if (remoteScope) params.set("remote_scope", remoteScope);
  if (category?.trim()) params.set("category", category.trim());
  for (const item of categories ?? []) {
    if (item.trim()) params.append("categories", item.trim());
  }
  if (experienceLevel?.trim()) {
    params.set("experience_level", experienceLevel.trim());
  }
  if (hasSalary !== undefined) {
    params.set("has_salary", String(hasSalary));
  }
  if (visaSponsorship !== undefined) {
    params.set("visa_sponsorship", String(visaSponsorship));
  }
  if (relocationAssistance !== undefined) {
    params.set("relocation_assistance", String(relocationAssistance));
  }
  if (educationRequirement?.trim()) {
    params.set("education_requirement", educationRequirement.trim());
  }
  if (experienceRequirement?.trim()) {
    params.set("experience_requirement", experienceRequirement.trim());
  }
  if (postedAfter) params.set("posted_after", postedAfter);
  if (postedBefore) params.set("posted_before", postedBefore);
  return params;
}
