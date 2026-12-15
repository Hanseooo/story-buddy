import { render } from "@testing-library/react";
import { expect, it } from "vitest";
import TermsOfService from "./page";

const V1_TEXT = "Stories and books belong to the student who wrote the story. As a teacher I use them only to teach and review within my classroom. I will not post, send, print for distribution, publish, enter into a contest or use in research any student's story or book without written permission from the student's parent or guardian and the student's agreement. If it is shared with permission, I will credit the student as agreed and not change their words. I will not sign in to a student's account to obtain copies. I will delete copies I hold when the student or parent asks.";

it("states the teacher's duty, the screenshot limit and the new date", () => {
  const { container } = render(<TermsOfService />);
  expect(container.querySelector("blockquote")?.textContent).toBe(V1_TEXT);
  expect(container).toHaveTextContent("cannot prevent screenshots or photos of a screen");
  expect(container).toHaveTextContent("Last updated: December 2026");
});
