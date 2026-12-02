import type { Metadata } from "next";
import { JobDiscoveryAdmin } from "./job-discovery-admin";

export const metadata: Metadata = {
  title: "Admin · Job Discovery",
  robots: { index: false, follow: false },
};

export default function JobDiscoveryAdminPage() {
  return <JobDiscoveryAdmin />;
}
