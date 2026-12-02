import type { JobLanguage, LanguageFilter } from "./job-discovery";

const ENGLISH = "English";
const GERMAN = "German";
const NOT_SPECIFIED = "Not specified";

const MANDATORY = "mandatory";
const PREFERRED = "preferred";
const OPTIONAL = "optional";
const WORKING = "working";

const LANGUAGE_ALIASES: Record<string, string> = {
  [ENGLISH]: "(?:english|englisch\\w*)",
  [GERMAN]:
    "(?:german|deutsch(?:e|en|er|es|kenntnisse|sprachig|" +
    "sprachige|sprachigen|sprachiger)?)",
};

const GAP = "[^.;,!?\\n]{0,40}";
const MAX_CUE_DISTANCE = 40;
const CLAUSE_SPLIT = /[.;,!?\n]+/;

const PREFERRED_CUES =
  "preferred|preferably|advantage|advantageous|a plus|nice to have|" +
  "beneficial|desirable|bonus|ideally|von vorteil|wünschenswert|" +
  "wunschenswert|bevorzugt|idealerweise|gerne";
const MANDATORY_CUES =
  "required|requirement|must|essential|mandatory|fluent|fluency|" +
  "proficient|proficiency|native|business fluent|working proficiency|" +
  "c1|c2|b2|verhandlungssicher|fließend|fliessend|zwingend|" +
  "erforderlich|vorausgesetzt|notwendig|muttersprache";
const OPTIONAL_CUES =
  "not\\s+(?:required|mandatory|necessary|needed)|optional|" +
  "nicht\\s+(?:erforderlich|zwingend|notwendig|vorausgesetzt)";
const WORKING_CUES =
  "working language|company language|office language|team language|" +
  "business language|corporate language|primary language|main language|" +
  "arbeitssprache|unternehmenssprache|bürosprache|buerosprache|" +
  "sufficient|enough";

const CUE_SOURCES: Record<string, string> = {
  not_preferred: "not\\s+preferred|nicht\\s+bevorzugt",
  [PREFERRED]: PREFERRED_CUES,
  [OPTIONAL]: OPTIONAL_CUES,
  [MANDATORY]: MANDATORY_CUES,
  [WORKING]: WORKING_CUES,
};

const WORKING_PATTERNS: Record<string, RegExp> = {};
const NO_LANGUAGE_PATTERNS: Record<string, string> = {};
for (const [language, alias] of Object.entries(LANGUAGE_ALIASES)) {
  WORKING_PATTERNS[language] = new RegExp(
    "(?:(?:working|company|office|team|business|corporate|" +
      `primary|main)\\s+language${GAP}${alias}|` +
      `${alias}${GAP}(?:working|company|office|team|business|` +
      `corporate|primary|main)\\s+language|` +
      `${alias}[-\\s]speaking\\s+(?:team|office|environment|company|` +
      `organisation|organization|workplace|culture|workforce)|` +
      `(?:work|working|communicate|communicating)\\s+in\\s+${alias}|` +
      `${alias}\\s+(?:is|as)\\s+(?:the\\s+)?(?:working|company|` +
      `office|team|business)\\s+language|` +
      `${alias}\\s+(?:is|as)\\s+(?:sufficient|enough)|` +
      `${alias}${GAP}(?:is\\s+)?(?:sufficient|enough)|` +
      `(?:arbeitssprache|unternehmenssprache|bürosprache|` +
      `buerosprache)${GAP}${alias}|` +
      `${alias}${GAP}(?:arbeitssprache|unternehmenssprache|` +
      `bürosprache|buerosprache))`,
    "i",
  );
  NO_LANGUAGE_PATTERNS[language] =
    `\\b(?:no|kein(?:e|en)?)\\s+(?:[a-zäöüß]+\\s+){0,2}${alias}\\b`;
}

interface MatchRange {
  start: number;
  end: number;
}

function allMatches(source: string, text: string): MatchRange[] {
  const regex = new RegExp(source, "gi");
  const matches: MatchRange[] = [];
  let match: RegExpExecArray | null;
  while ((match = regex.exec(text)) !== null) {
    matches.push({
      start: match.index,
      end: match.index + match[0].length,
    });
    if (match[0].length === 0) regex.lastIndex += 1;
  }
  return matches;
}

function distance(
  languageStart: number,
  languageEnd: number,
  cueStart: number,
  cueEnd: number,
): number {
  if (cueStart >= languageEnd) return cueStart - languageEnd;
  if (languageStart >= cueEnd) return languageStart - cueEnd;
  return 0;
}

function cueCandidates(
  clause: string,
): { kind: string; start: number; end: number }[] {
  const candidates: { kind: string; start: number; end: number }[] = [];
  for (const [kind, source] of Object.entries(CUE_SOURCES)) {
    for (const match of allMatches(source, clause)) {
      candidates.push({ kind, start: match.start, end: match.end });
    }
  }
  return candidates;
}

function statusForClause(
  clause: string,
  language: string,
): string | null {
  const alias = LANGUAGE_ALIASES[language];
  const languageMatches = allMatches(alias, clause);
  if (languageMatches.length === 0) return null;

  const candidates = cueCandidates(clause);
  const noLanguage = allMatches(NO_LANGUAGE_PATTERNS[language], clause)[0];
  const statuses: string[] = [];

  for (const languageMatch of languageMatches) {
    if (noLanguage) {
      const gap = distance(
        languageMatch.start,
        languageMatch.end,
        noLanguage.start,
        noLanguage.end,
      );
      if (gap <= MAX_CUE_DISTANCE) {
        statuses.push(OPTIONAL);
        continue;
      }
    }

    const local: { distance: number; kind: string }[] = [];
    for (const candidate of candidates) {
      const gap = distance(
        languageMatch.start,
        languageMatch.end,
        candidate.start,
        candidate.end,
      );
      if (gap <= MAX_CUE_DISTANCE) {
        local.push({ distance: gap, kind: candidate.kind });
      }
    }

    if (local.length === 0) continue;
    if (local.some((item) => item.kind === "not_preferred")) {
      statuses.push(OPTIONAL);
    } else if (local.some((item) => item.kind === PREFERRED)) {
      statuses.push(PREFERRED);
    } else {
      local.sort((a, b) => {
        if (a.distance !== b.distance) return a.distance - b.distance;
        const rank = (kind: string) =>
          kind === OPTIONAL ? 0 : kind === MANDATORY ? 1 : 2;
        return rank(a.kind) - rank(b.kind);
      });
      statuses.push(local[0].kind);
    }
  }

  for (const status of [MANDATORY, PREFERRED, OPTIONAL]) {
    if (statuses.includes(status)) return status;
  }
  return null;
}

function statusFor(text: string, language: string): string | null {
  const statuses = text
    .split(CLAUSE_SPLIT)
    .map((clause) => statusForClause(clause, language))
    .filter((status): status is string => status !== null);

  for (const status of [MANDATORY, PREFERRED, OPTIONAL]) {
    if (statuses.includes(status)) return status;
  }
  return null;
}

function workingLanguages(text: string): string[] {
  return [ENGLISH, GERMAN].filter((language) =>
    WORKING_PATTERNS[language].test(text),
  );
}

function formatWorking(languages: string[]): string {
  if (languages.length === 0) return NOT_SPECIFIED;
  if (languages.length === 1) return languages[0];
  return languages.join(" and ");
}

export function classifyLanguage(
  description: string | null | undefined,
): JobLanguage {
  const text = (description ?? "").toLowerCase();
  const statuses: Record<string, string | null> = {
    [ENGLISH]: statusFor(text, ENGLISH),
    [GERMAN]: statusFor(text, GERMAN),
  };

  const mandatory = [ENGLISH, GERMAN].filter(
    (language) => statuses[language] === MANDATORY,
  );
  const preferred = [ENGLISH, GERMAN].filter(
    (language) => statuses[language] === PREFERRED,
  );
  const optional = [ENGLISH, GERMAN].filter(
    (language) => statuses[language] === OPTIONAL,
  );

  let working = workingLanguages(text);
  if (working.length === 0 && mandatory.length > 0) {
    working = mandatory;
  }

  return {
    working_language: formatWorking(working),
    mandatory,
    preferred,
    optional,
    requirements_specified:
      mandatory.length > 0 ||
      preferred.length > 0 ||
      optional.length > 0,
  };
}

export function matchesLanguageFilter(
  languageInfo: JobLanguage,
  filter: LanguageFilter | null | undefined,
): boolean {
  if (!filter) return true;

  const mandatory = new Set(languageInfo.mandatory);
  const detected = new Set([
    ...languageInfo.mandatory,
    ...languageInfo.preferred,
    ...languageInfo.optional,
  ]);
  const working = languageInfo.working_language || NOT_SPECIFIED;
  const englishSignal = detected.has(ENGLISH) || working.includes(ENGLISH);
  const germanSignal = detected.has(GERMAN) || working.includes(GERMAN);
  const unspecified =
    !languageInfo.requirements_specified && working === NOT_SPECIFIED;

  if (filter === "english") {
    return (englishSignal || unspecified) && !mandatory.has(GERMAN);
  }
  if (filter === "german") {
    return (germanSignal || unspecified) && !mandatory.has(ENGLISH);
  }
  return englishSignal || germanSignal || unspecified;
}
