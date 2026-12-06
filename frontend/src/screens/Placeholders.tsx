/** The screen for an address that leads nowhere. */
import { PageTitle, Shell } from "../components/Shell";
import { Card } from "../components/ui";
import { Link } from "../lib/router";

export function NotFound() {
  return (
    <Shell section="home">
      <PageTitle title="Page not found" />
      <Card class="p-6">
        <p class="mb-3">That address doesn't lead anywhere in PartTrail.</p>
        <Link href="/" class="font-semibold text-accent no-underline">
          Go to Home
        </Link>
      </Card>
    </Shell>
  );
}
