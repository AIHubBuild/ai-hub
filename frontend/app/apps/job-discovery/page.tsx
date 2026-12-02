import type { Metadata } from "next";
import { AppHeader } from "../../components/app-header";
import { JobDiscoveryWorkspace } from "./job-discovery-workspace";

export const metadata: Metadata = {
  title: "Global Job Discovery",
  description:
    "Search current job listings from approved public employer sources by country, language, category, experience and workplace.",
};

function BriefcaseIcon() {
  return (
    <svg
      className="h-4 w-4"
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <rect x="2.5" y="6.5" width="15" height="10" rx="2" />
      <path d="M7 6.5V5a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v1.5M2.5 10.5h15" />
    </svg>
  );
}

export default function JobDiscoveryPage() {
  return (
    <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-10 sm:px-6 sm:py-12 lg:px-8">
      <AppHeader
        eyebrow="Job Discovery"
        title="Discover opportunities worldwide."
        description="Search job listings from approved public employer sources by country, language, category, experience and workplace. Open the original employer application page and compare a role with your CV. Always confirm details on the employer’s listing."
        icon={<BriefcaseIcon />}
      />
      <JobDiscoveryWorkspace />
    </main>
  );
}
