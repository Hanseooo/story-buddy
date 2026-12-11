# Story rights: how are pupils' stories protected from being shared outside?

Researched 2026-12-11. Not legal advice. Labels: **measured** (ran or counted), **documented** (law, issuance, terms or repo file says so), **inferred** (my reading, not tested). No code was changed.

The panel question is the owner's recollection; the wording is unconfirmed. No item for it is in `.scratch/post-technical-defense/map.md`.

## Conclusion

Build the teacher duty clause, accepted once per version and recorded server-side. It holds up as proof that an adult teacher was told the rule and agreed to it. It does not:

- bind or give consent for the child or the parent,
- replace guardian consent under the Data Privacy Act,
- give anyone permission to publish a child's story,
- stop copying.

So say to the panel: the pupil owns the story by law, the teacher agrees to a written duty, the app has no public sharing and no teacher download, and screenshots cannot be prevented.

A "don't show this again" checkbox is the wrong design. It records a wish to hide a notice, not agreement.

## 1. Philippine law

### 1.1 Who owns the story

| Point | Rule | Source |
|---|---|---|
| A child can own copyright | The author is a natural person and the work is protected from creation. No age condition appears in these sections | documented: RA 8293 secs. 171.1, 172.1, 178.1 [1] |
| School or class work | Employer ownership applies only to employees. A pupil is not one, so writing it for class gives the school or teacher nothing | documented: sec. 178.3; the application to pupils is inferred |
| Commissioned work | Copyright stays with the creator unless there is a written stipulation | documented: sec. 178.4 |
| Transfer | No assignment without a written indication of that intention | documented: sec. 180.2 |
| Joint authorship | A teacher who only gives feedback or approves does not become a co-author. One who writes parts might | sec. 178.2 documented; application inferred |
| School IP policy | Schools and universities shall adopt IP policies covering use and creation of IP and fair use guidelines | documented: RA 10372, new sec. 230 [2] |

### 1.2 Moral rights

Documented, sec. 193 [1]: the author may require attribution, may alter or withhold the work from publication, may object to distortion or derogatory treatment, and may object to misuse of their name. Waiver needs a written instrument (sec. 195). They last the author's life plus 50 years (sec. 198.1).

Inferred: a teacher who posts a story without the pupil's name, edits it, or publishes it against the pupil's wish touches moral rights even where a copying exception applies. The PDF carries no author name (`backend/app/pdf_export.py`: title, pictures, redacted captions, page numbers). That protects privacy, but a copy that leaves the app carries no attribution either.

### 1.3 What a teacher or school may do without permission

Documented, RA 8293 as amended [1][2]:

- 184.1(b) quotation, with source and author named.
- 184.1(e) use as illustration for teaching, within fair use, with source and author named.
- 184.1(h) use under the direction of an educational institution in the public interest, within fair use.
- 185 fair use, judged on four factors. RA 10372 names teaching, including a limited number of copies for classroom use.
- 187 private reproduction of one copy applies to published works. A classroom story is probably not published (inferred).

Inferred: showing a story to the class or keeping a copy for grading is low risk. Posting it on social media, putting it in a compilation, entering it in a contest or using it in a teacher's portfolio or research is not covered with any confidence. The clause should require written permission for those.

### 1.4 DepEd

- A Schools Division memo (Region IV-A) reproduces DM 151 s. 2020: learners' names, sections, addresses and personal information are not posted publicly online without parental consent [3]. It is a division site, not the national order text.
- No DepEd Order on copyright in learner work was found. **Inconclusive**, not proof that none exists.

### 1.5 Data privacy (RA 10173 and NPC)

| Point | Source |
|---|---|
| Consent is freely given, specific, informed and evidenced by written, electronic or recorded means | RA 10173 sec. 3(b) [4] |
| Age and education are sensitive personal information | sec. 3(l) |
| Unauthorized disclosure carries criminal penalties | sec. 32 |
| Sec. 4 excludes information processed for journalistic, artistic, literary or research purposes. Do not rely on this for a school product without a lawyer's reading | sec. 4 |
| Consent must not be bundled with things the service does not need. It needs a clear assenting act, must be demonstrable (what was shown, when, what the person did), and withdrawal must be as easy as giving | NPC Circular 2023-04 [5] |
| A child is anyone under 18. Parental involvement may be necessary, particularly at heightened risk. Defaults should be high privacy, with age-appropriate notices. Self-declaration may be inadequate | NPC Advisory 2024-03 [6] |
| That advisory does not set an age of digital consent and does not itself make parental consent mandatory | NPC FAQ [7] |

A story can hold a child's own name, family details, health or home facts. Redaction reduces this. The raw text is still stored and readable by the teacher (section 4).

### 1.6 Can a pupil agree to terms?

Documented: unemancipated minors cannot give consent (Civil Code art. 1327). Contracts so made are voidable, binding until annulled (art. 1390). Nobody may contract for another without authority (art. 1317) [8]. Majority is 18 (RA 6809 [9]).

Inferred: a Grade 5 or 6 pupil's tick, or the teacher's tick "for" the pupil, is no safe basis for a licence over the story or for consent to process their data. That needs a parent or guardian, in writing. The terms today say "Teachers are responsible for obtaining guardian consent before adding a student" (`frontend/app/terms/page.tsx`). The app records nothing about it.

### 1.7 AI illustrations

- IPOPHL has **draft** guidelines (consultation, comments due 30 October 2026): registration protects human original expression, and general prompting gives no copyright over the output. They are not a final ruling on copyrightability [10][11]. One news report states it more strictly than the others. **Inconclusive** until final.
- Inferred: treat the text as the pupil's work and make no ownership claim over the pictures. Say "the pictures are AI-generated; the law on their copyright is unsettled". Keep the no-sharing duty on the whole book, because the duty is contractual and does not depend on who owns a picture.

### 1.8 Provider and model licences

- Qwen-Image and Qwen-Image-Edit-2511 are Apache 2.0 [12][13].
- fal: customer owns its input; fal gets a licence to process it; no warranty that output is non-infringing or that the customer gets IP rights in it; the customer warrants it has the rights and consents for the input [14].
- OpenRouter: user keeps rights in input; output rights follow each model's terms; opting in to prompt logging grants a broad perpetual licence [15]. **Owner should confirm that setting is off.** Not checked, it needs a login.
- Licences of the text, judge and moderation models were not checked. They do not draw the illustrations.

## 2. What an acknowledgement achieves

- Documented: RA 8792 gives electronic data messages, signatures and contracts legal effect and admissibility (secs. 6 to 8, 12, 13, 16) [16].
- No Supreme Court decision on clickwrap was found (**inconclusive**). The common view that an explicit accept is stronger than a "by using this you agree" line is **inferred** here.
- Achieves: evidence that a named account was shown a specific text and accepted it at a time. Grounds to suspend an account. Weight in a school complaint.
- Does not achieve: any right for the pupil against a stranger who receives a copy, consent from anyone else, or proof the person at the keyboard was the teacher.

Current state (measured by grep): signup has only a passive line "By signing up, you agree to..." (`frontend/app/signup/page.tsx:201`). No migration or endpoint records any acceptance.

### Good practice for recording it

- Store server-side: user id, document key, version, SHA-256 of the exact text, server timestamp. Append only. IP address and user agent are more personal data and are not needed for this.
- One explicit action: an unticked checkbox plus "Agree and continue". Escape or close means "not accepted" and offers sign out.
- Ask again only when the version changes. No "don't show again".
- Enforce on the server (classroom creation, add student, review and approve), not only by showing a modal.
- Keep old texts in the repo so a stored hash can be matched to words.
- Existing teacher accounts get the modal at next login.
- Keep it separate from the privacy notice and from any data consent (NPC 2023-04, no bundling).
- Link to the full terms and let the teacher reread the accepted text later.

This needs a new table (the next migration number) and an endpoint. Under the project rules that is a schema and API decision for the owner to approve, and likely an ADR.

## 3. How other platforms word it

| Platform | Student work | Teacher or customer duty |
|---|---|---|
| Seesaw [17][18] | "You will own all User Content" as between Seesaw and the customer | Customer gives notices and obtains rights and consents; teachers control who sees and shares; users warrant written consent of identifiable people |
| Book Creator [19] | Customer represents it owns or controls the rights | Publishing is at the customer's discretion; student-information warranties; social posting at own risk |
| Storybird [20] | Fetch returned almost nothing | **Inconclusive** |

Documented pattern: the platform disclaims ownership and pushes consent duties onto the teacher or school in the terms. I saw no mention of a separate teacher modal in the pages read; that does not show they have none.

## 4. How a teacher can take a story out today (code read, not run)

| Route | Open? | Evidence |
|---|---|---|
| Teacher "Download PDF" | No | ADR-072 decision 1; `_approved_book` in `backend/app/pdf_export.py` requires a student |
| **Reset a pupil's password, sign in as the pupil, download the PDF** | **Yes** (inferred) | `backend/app/classrooms.py:188-209` returns the new password. The forced password change comes first, then PDF download works for any approved classroom book |
| Read and copy the title and story text, including the unredacted original | Yes | `frontend/app/classroom/[classroomId]/books/page.tsx:78` selects `input_text`; RLS "teachers read classroom jobs" (`supabase/migrations/0008_authorization_surface.sql`) |
| Right-click save or drag a picture | Yes (inferred) | pictures are ordinary images on signed URLs |
| Copy a picture link and send it | Yes, works with no login for up to an hour | ADR-086; `frontend/lib/signedUrls.ts` |
| Browser print or "save as PDF" of the page | Yes (inferred) | no print rule for books found |
| Developer tools, direct API reads | Yes (inferred) | same data the page uses |
| Screenshot, screen recording, phone camera | Yes | nothing in a web page can stop it |

Related: classmates can read and download approved books (ADR-072), so the duty clause on teachers does not cover pupils copying a classmate's book.

### Measures

| Measure | Effect | Cost or tradeoff |
|---|---|---|
| Close the impersonation route: clause forbids signing in as a pupil; show the pupil a "your password was reset" notice or log resets | Deters and detects. Cannot be blocked while teachers manage pupil accounts | Small; the log needs schema |
| Stop sending the unredacted `input_text` to the books page where the teacher does not need it | Removes one copy source and a privacy exposure | The title falls back to it today; review screens may need it |
| Shorter signed-link lifetime | Narrows the forwarded-link window | Reloads and slow connections break more often |
| Visible watermark in the PDF and on teacher views (classroom, pupil) | Traces and discourages reposting. Croppable | Hurts a keepsake. Not chosen by the owner |
| Disable right-click or text selection | Stops nothing determined, breaks accessibility | Do not do it |
| DRM-style screenshot blocking | Not available on the web | None |

None of these prevents screenshots or a photo of the screen.

## 5. Options

**Wording and acknowledgement**

| Option | For | Against |
|---|---|---|
| A. Add a clause to the terms only | Cheapest | Passive signup line is weak evidence; existing teachers never see it |
| B. Clause plus one-time modal with "don't show again" stored in the browser | Quick | No usable record; lost on another device; not re-shown on change |
| **C. Clause plus versioned, server-recorded acceptance** (recommended, owner's preference) | Demonstrable; re-asked on change; enforceable at endpoints | Table, endpoint, modal, tests |
| D. C plus a recorded guardian consent per pupil, with a separate publish-permission slip | Covers the gap C leaves | Paper process or more build. **Required before real children** |

**Suggested clause (draft for the adviser)**

> Stories and books belong to the pupil who wrote the story. As a teacher I use them only to teach and review within my classroom. I will not post, send, print for distribution, publish, enter into a contest or use in research any pupil's story or book without written permission from the pupil's parent or guardian and the pupil's agreement. If it is shared with permission, I will credit the pupil as agreed and not change their words. I will not sign in to a pupil's account to obtain copies. I will delete copies I hold when the pupil or parent asks.

**Also fix, regardless of option**

- `frontend/app/privacy/page.tsx` says only the pupil and teacher can see work. Classmates see approved books, and researchers can read some jobs (ADR-079 run viewer). Drift.
- The same page says infrastructure is in Singapore. `docs/TECH_STACK.md:42` and `docs/capstone/hardware_and_hosting.md` say Northflank North America; the Supabase region is recorded nowhere.
- Terms section 4 says nothing about the AI pictures, attribution, or what licence the service needs to store, process and display the story.
- `docs/capstone/research-changelog.md` (2026-10-10) records the decision to keep donated-story IDs, plot summaries and character names in the public repository. A panel asking about pupils' IP may ask about this. The study consent draft covers donation, not it.

## 6. Recommendation

1. Option C with the clause above, in English plus a plain summary.
2. Fix the privacy-page drift in the same change.
3. State in the terms that screenshots and photos cannot be prevented.
4. Do not add watermarks or right-click blocks now.
5. Before any real child uses it: Option D, and decide about the password-reset route.

## 7. For a lawyer or adviser to confirm

- Whether one teacher clause is enough for the demo, and what a school must sign.
- The guardian consent wording, and a separate permission for publishing.
- Where fair use and sec. 184 end for teachers.
- Whether sec. 4 of RA 10173 (literary purpose) changes anything.
- Whether the school needs a sec. 230 IP policy that this must match.
- Current DepEd orders on learner work and learner data.
- IPOPHL's final AI guidelines.
- The research use of donated stories described in the public repository.

## Sources

1. RA 8293: https://lawphil.net/statutes/repacts/ra1997/ra_8293_1997.html
2. RA 10372: https://lawphil.net/statutes/repacts/ra2013/ra_10372_2013.html
3. Division memo reproducing DM 151 s. 2020: https://www.depeddasma.edu.ph/dm-no-151-s-2020-data-privacy-on-the-issuance-of-learners-and-teachers-personal-information-in-the-new-normal/
4. RA 10173: https://lawphil.net/statutes/repacts/ra2012/ra_10173_2012.html
5. NPC Circular 2023-04: https://privacy.gov.ph/wp-content/uploads/2023/11/NPC-Circular-No.-2023-04_Guidelines-on-Consent_07Nov2023.pdf
6. NPC Advisory 2024-03: https://privacy.gov.ph/wp-content/uploads/2024/12/Advisory-2024.12.17-Guidelines-on-Child-Oriented-Transparency-w-SGD.pdf
7. NPC FAQ on that advisory: https://privacy.gov.ph/wp-content/uploads/2024/12/FAQs-Advisory-on-Guidelines-on-Child-Oriented-Transparency.pdf
8. Civil Code: https://lawphil.net/statutes/repacts/ra1949/ra_386_1949.html
9. RA 6809: https://lawphil.net/statutes/repacts/ra1989/ra_6809_1989.html
10. IPOPHL news on the draft (direct fetch returned an empty page; content taken from search results): https://www.ipophil.gov.ph/news/ipophls-new-draft-guidelines-put-human-creativity-at-the-center-of-copyright-registration-for-ai-related-works/
11. https://business.inquirer.net/611675/ipophl-drafts-copyright-rules-for-ai-assisted-works
12. https://huggingface.co/Qwen/Qwen-Image
13. https://huggingface.co/Qwen/Qwen-Image-Edit-2511
14. https://fal.ai/legal/terms-of-service
15. https://openrouter.ai/terms
16. RA 8792: https://lawphil.net/statutes/repacts/ra2000/ra_8792_2000.html
17. https://seesaw.com/terms-of-service/
18. https://seesaw.com/terms-of-service/end-user-terms/
19. https://bookcreator.com/legal/terms-of-service/
20. https://storybird.com/terms-of-service
