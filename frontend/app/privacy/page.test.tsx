import { render } from "@testing-library/react";
import { expect, it } from "vitest";
import PrivacyPolicy from "./page";

it("says who can see a student's work and names no region", () => {
  const { container } = render(<PrivacyPolicy />);
  expect(container).toHaveTextContent(
    "A student's work can be seen by the student, their teacher, classmates once the teacher approves the book, and authorized project researchers, who can also see stories that failed or were not approved.");
  expect(container).not.toHaveTextContent("Only the student and their teacher");
  expect(container).not.toHaveTextContent("Singapore");
  expect(container).toHaveTextContent("Last updated: December 2026");
});
