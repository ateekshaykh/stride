# Stride demo: setup and script

**Main site:** `https://www.python.org` (it trips the most checks)
**Second site, for claims and AI visibility:** `https://basecamp.com`
**Competitor and comparison:** `https://www.djangoproject.com`

Length: about 10 minutes of speaking.

Lines marked **SAY** are what you read. Lines marked **DO** are what you click. **NEW** marks what we added.

---

## Before you record (about 15 minutes)

### 1. Start the app on a clean database

This keeps your own history off the screen. If the app is already running, stop it first. Run these one at a time, in the project folder, all in the same terminal window. The settings last only while that window is open, so your normal setup is untouched.

```powershell
$env:DATABASE_URL = 'sqlite:///demo.db'
```

```powershell
$env:REQUIRE_LOGIN = '1'
```

```powershell
$env:ANALYSIS_CACHE_MINUTES = '180'
```

```powershell
python manage.py create-user demo@example.com
```

```powershell
python app.py
```

Then open http://127.0.0.1:8000 and sign in as `demo@example.com`.

The third line makes a finished report come back at once for 3 hours, so you do not wait on camera.

### 2. Fill it with data, in this order

1. **Analyze** `https://basecamp.com`. Wait for the report.
2. **Analyze** `https://www.python.org`. Wait for the report.
3. **Dashboard** → Monitoring → track `https://www.python.org`, Daily.
4. Under that row: **Performance budget** → **Use Google's "good" limits** → **Save budget**.
5. Under that row: **Compare with competitors** → add `https://www.djangoproject.com`.
6. Press **Run now** and wait about 2 minutes. This makes a second run, so the trend charts and competitor scores appear.
7. **AI visibility** → add a brand: name `Basecamp`, website `https://basecamp.com`, and these five questions:
   - `Which project management tool is best for a small team that wants one flat price?`
   - `Which popular project management tools should a small team avoid, and why?`
   - `Is there a free project management tool for a team of three?`
   - `Which project management tools are too limited for agencies that need Gantt charts and time tracking?`
   - `What do small agencies use to manage client projects?`
8. Press **Run now** and wait about 1 minute.
9. **Compare** → enter `https://www.python.org, https://www.djangoproject.com` and run it.

**Do not reload the page after this.** The comparison stays on screen only until a reload.

### 3. Check before pressing record

- Go to **Analyze**, type `https://www.python.org` and press the arrow. The report should appear at once.
- Open a second **private window** at http://127.0.0.1:8000 for the landing page. Keep it ready.
- Read your AI visibility card. Note how many answers name you and which labels appear. AI answers change from day to day.
- Read the "AI comparison" text under the table, so nothing in it surprises you. It is written fresh by an AI each time.

---

## The script

### 1. Opening (private window, landing page)

**DO** Show the landing page and scroll slowly.

**SAY**
> This is Stride. You give it a web page, and it tells you how fast it is, how well search engines can read it, how ready it is for AI assistants, and whether people with disabilities can use it. Then it tells you what to fix first.
> I'll show every feature, and point out what's new along the way.

### 2. Run an analysis (signed-in window)

**DO** Open **Analyze**. Type `https://www.python.org` and press the arrow.

**SAY**
> I'll analyze python.org. A first run takes a minute or two, because it opens the page in a real browser. I ran this one earlier, so it comes back straight away.

### 3. The scores

**DO** Point at the big number, then each bar, then the three counts.

**SAY**
> At the top is one overall score out of 100. It averages SEO, AI-search readiness and Google's PageSpeed score.
> There's an accessibility score too, kept separate from that average.
> And the counts: how many checks fail, how many are warnings, and how many pass.

### 4. AI recommendations

**DO** Scroll to **AI recommendations**. Point at Impact, Effort, Quick win, and "Based on".

**SAY**
> The AI writes recommendations from the results, with the quick wins first. Each one shows its impact and effort, and which checks or measurements it rests on, so it isn't generic advice.
> **New:** when something is only an AI model's opinion and not a measurement, it says "AI opinion" or "AI judgment". You always know which is which.

### 5. Speed and Core Web Vitals

**DO** Scroll through **Load & weight**, **Core Web Vitals**, **Real-user Core Web Vitals** and the technology line.

**SAY**
> Here's the speed: time to first byte, total load time, page weight, total weight, number of requests, caching and compression.
> Then Google's Core Web Vitals. Largest Contentful Paint is how soon the main content shows. Layout shift is how much the page jumps around. Interaction delay is how quickly it responds.
> The first set is measured in our own browser. The second is from real visitors, through Google.
> It also detects what the site is built with, here the nginx web server, and fits its advice to that.

**DO** Scroll to **Slow resources**, then **Page weight by type** and the **Request waterfall**.

**SAY**
> It lists any slow files, splits the page weight into fonts, styles, scripts and images, and shows every request on a timeline, so you can see what's holding the page back.

### 6. SEO checks (ten)

**DO** Open **SEO checks**. Open one **Copy-ready fix** and press **Copy**.

**SAY**
> There are ten SEO checks: HTTPS, title tag, meta description, canonical tag, heading structure, image alt text, mobile viewport, robots.txt, sitemap, and broken links.
> python.org's title is too short, there's no canonical tag, there are five main headings where there should be one, and no sitemap.
> Many failures come with a copy-ready fix. It's the actual code to paste in, built from the page's own content.

### 7. AI-search checks (ten)

**DO** Open **GEO/AEO checks**.

**SAY**
> This is what decides whether AI assistants can find and quote you. Ten checks:
> whether AI crawlers are allowed in; an llms.txt file; structured data; whether the opening says plainly what the page is about; question-and-answer headings; a named author; publish dates; how fresh the content is; links to outside sources; and whether the text is there without running JavaScript.
> **New:** the "opening says what the page is about" check used to count words. Now an AI decision model called Jev actually reads it.

### 8. Content quality (NEW)

**DO** Scroll to **Content quality (AI judgment)**.

**SAY**
> **This whole section is new.** Code can count characters in a title, but it can't tell whether the title means anything. So Jev reads the words.
> It asks six things: does the title say what this page is about; does the meta description match the page; does it give a reason to click; are there concrete details; are big claims backed up; and is it clear who the page is for.
> It also says what kind of page this is. Here it flags the title: "Welcome to Python.org" doesn't say what the page offers.
> It's advice only. It changes no score, and when the model isn't sure, the question is left out.

**DO** Go to **Dashboard**, find basecamp.com in the overview, choose it and open its latest report. Scroll to **Content quality**.

**SAY**
> On Basecamp's home page it also finds strong claims that aren't backed up.

### 9. Accessibility

**DO** Return to **Analyze**, run `https://www.python.org` again (instant), and open **Accessibility checks**.

**SAY**
> Accessibility uses axe-core, an industry-standard engine. Each failing rule shows how serious it is, how many elements break it, an example, and a link on how to fix it. Here we have contrast problems and broken menu roles.
> Automated tests only find part of the problems, and the report says so.

### 10. Sharing

**DO** Point at **Copy link**, **Download JSON** and **Save as PDF**. Press **Copy link** and paste it into the private window.

**SAY**
> A report can be shared with a link that works for 30 days, even for someone without an account. It can also be saved as a PDF or downloaded as data.

(While the app runs on your own computer, the link only opens on this computer.)

### 11. Dashboard, monitoring and alerts

**DO** Open **Dashboard**. Choose python.org in the overview.

**SAY**
> The dashboard keeps every site I've analyzed, what changed since the last run, and charts of speed over time.

**DO** Scroll to **Monitoring**. Point at the frequency, the webhook box and **Run now**.

**SAY**
> Any page can be re-checked daily or weekly. If a score drops or a check gets worse, it sends an alert to Slack, Discord or any web address, and says why.
> **New:** an AI's opinion can't trigger false alarms. The content section never alerts, and the AI-judged opening check only alerts on a large fall.

**DO** Open **Performance budget**.

**SAY**
> I can set limits. python.org is over Google's "good" limit for layout shift, so I'd be alerted when a page first crosses a line like this.

**DO** Open **Compare with competitors**.

**SAY**
> I can track up to three competitors beside my page, and see where they pass a check that I don't.

### 12. Compare

**DO** Open **Compare**, where the earlier result is showing. Show the score cards and the table, then scroll to **AI comparison**.

**SAY**
> I can also compare up to four sites side by side. Django's site beats python.org on SEO and accessibility; python.org is ahead on AI-search readiness. The best value in each row is marked.
> Underneath, the AI sums up who is ahead on what and by how much, and leaves the fixes to each site's full report.

### 13. AI visibility (with two NEW parts)

**DO** Open **AI visibility**. Point at "Named in ... answers".

**SAY**
> This answers a different question: when a buyer asks an AI assistant for what you sell, does it mention you?
> I gave five questions that never name the brand. Each was asked to an AI with web search, and every answer is kept so you can read it. It also shows who got recommended and which sites were cited instead.

**DO** Point at the summary line, then at the labels beside the questions.

**SAY**
> **New:** being named isn't enough, because "avoid this tool" also counts as a mention. So each answer that names you is now marked: recommended, only mentioned, advised against, or possibly another company with the same name.

**DO** Point at "Your pages answer ... questions", then open one question.

**SAY**
> **Also new:** it checks whether your own website answers each question. It picks the most likely page and reads it. Where the answer is missing, you know what to write next.

**DO** Type a website into the box below, press **Suggest questions**, show the drafts, then press **Cancel**.

**SAY**
> And it can draft the questions for you from your own page.

### 14. Ask AI

**DO** Go to **Analyze** and run `https://www.python.org` once more (instant), so it is the open report. Then open **Ask AI** and type: `What should I fix first?`

**SAY**
> I can ask questions in plain English. It answers from the real results, not from guesses.

**DO** Type: `Which of those were measured, and which are an AI opinion?`

**SAY**
> **New:** it separates what was measured from what is only an AI's opinion, and marks the opinions.

### 15. Account and dark mode

**DO** Click your email at the bottom of the sidebar.

**SAY**
> Accounts have two-factor sign-in, a daily or weekly digest to Slack or Discord, or by email where a mail server is set up, a full export of your data, and account deletion.

**DO** Go back and switch on **Dark mode**.

### 16. Close

**SAY**
> So that's Stride: speed, SEO, accessibility and AI-search checks, with fixes you can paste in, monitoring, comparison and visibility tracking.
> What we added: an AI reading of your content, a clear line between measurement and opinion, fewer false alerts, how AI answers talk about you, and whether your own site answers your buyers' questions.
> The AI judgments can be wrong, and the app says so wherever it uses them. Thanks for watching.

---

## If something looks different

The numbers change from run to run and from day to day, so **read what is on screen**. In my trial run:

| Where | What I saw |
|---|---|
| python.org report | overall 81; SEO 75; AI search 82; PageSpeed 86; accessibility 74; 6 failing, 10 warnings, 60 passing |
| Content quality | python.org: title flagged. basecamp.com: title and claims flagged |
| Performance budget | 1 limit over (layout shift) |
| AI visibility | named in 2 of 5 answers |

- **No "Advised against" label:** the AI answered differently that day. Press **Run now** again (3 times an hour at most), or describe the labels you do have.
- **Report takes long on camera:** more than 3 hours have passed since you prepared, or the app was started without the third setup line. Cut the wait out when editing.
- **AI text says it is unavailable:** check your OpenAI credit before recording.
