import { cleanup, fireEvent, render, screen } from "@testing-library/preact";
import { afterEach, describe, expect, it } from "vitest";
import { Link, match, navigate, useLocation, withParams } from "../src/lib/router";
import { goTo } from "./helpers";

afterEach(cleanup);

function Where() {
  const location = useLocation();
  return (
    <p>
      <span data-testid="path">{location.path}</span>
      <span data-testid="q">{location.params.get("q") ?? ""}</span>
      <Link href="/customers?q=ridge">Customers</Link>
    </p>
  );
}

describe("router", () => {
  it("matches patterns", () => {
    expect(match("/customers/:id", "/customers/abc%20d")).toEqual({ id: "abc d" });
    expect(match("/customers/:id", "/customers")).toBeNull();
    expect(match("/customers/:id", "/parts/1")).toBeNull();
    expect(match("/", "/")).toEqual({});
  });

  it("changes query values", () => {
    const location = { path: "/customers", params: new URLSearchParams("q=a&filter=owes") };
    expect(withParams(location, { q: "b", filter: null })).toBe("/customers?q=b");
    expect(withParams(location, { q: null, filter: null })).toBe("/customers");
  });

  it("follows links without reloading, and Back", async () => {
    goTo("/");
    render(<Where />);
    fireEvent.click(screen.getByText("Customers"));
    expect(screen.getByTestId("path").textContent).toBe("/customers");
    expect(screen.getByTestId("q").textContent).toBe("ridge");
    navigate("/parts", { replace: true });
    expect(await screen.findByText("/parts")).toBeTruthy();
    window.history.pushState(null, "", "/settings");
    window.dispatchEvent(new PopStateEvent("popstate"));
    expect(await screen.findByText("/settings")).toBeTruthy();
  });

  it("leaves ctrl-click and other buttons to the browser", () => {
    goTo("/");
    render(<Where />);
    fireEvent.click(screen.getByText("Customers"), { ctrlKey: true });
    fireEvent.click(screen.getByText("Customers"), { button: 1 });
    expect(screen.getByTestId("path").textContent).toBe("/");
  });
});
