/** Screens that arrive with the next days of the plan, and "not found". */
import { PageTitle, type Section, Shell } from "../components/Shell";
import { Card } from "../components/ui";
import { useSession } from "../lib/auth";
import { Link } from "../lib/router";

export function Home() {
  const { me, can } = useSession();
  const first = me.full_name.split(/\s+/)[0];
  return (
    <Shell section="home">
      <PageTitle title={`Hello, ${first}`} detail="Your dashboard is on its way. Meanwhile:" />
      <div class="grid gap-4 sm:grid-cols-2">
        {can("view_customers") && (
          <Card class="p-5">
            <h2 class="font-semibold text-lg mb-1">Customers</h2>
            <p class="text-muted mb-3">Find a customer and what you charged them for any part.</p>
            <Link href="/customers" class="font-semibold text-accent no-underline">
              Open customers →
            </Link>
          </Card>
        )}
        <Card class="p-5">
          <h2 class="font-semibold text-lg mb-1">Search</h2>
          <p class="text-muted">
            Use the search bar at the top for parts, customers and invoice numbers. Press Ctrl K to
            jump there.
          </p>
        </Card>
      </div>
    </Shell>
  );
}

export function ComingSoon(props: { section: Section; title: string }) {
  return (
    <Shell section={props.section}>
      <PageTitle title={props.title} />
      <Card class="p-6">
        <p>This screen is being built next. Everything else already works.</p>
      </Card>
    </Shell>
  );
}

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
