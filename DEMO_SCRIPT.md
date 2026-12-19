# Stride demo: what's new

**One site:** `https://basecamp.com`

Length: about 4 minutes of speaking.

Lines marked **SAY** are what you read. Lines marked **DO** are what you click.

---

## Before you record (about 5 minutes)

### 1. The app

If http://127.0.0.1:8000 shows the sign-in page from your demo start, you are set. Sign in as `demo@example.com`.

To start it again later, run these one at a time in the project folder, in one terminal window:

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
python app.py
```

### 2. Fill it with data

1. **Analyze** `https://basecamp.com` and wait for the report.
2. **AI visibility** → add a brand: name `Basecamp`, website `https://basecamp.com`, and these five questions:
   - `Which project management tool is best for a small team that wants one flat price?`
   - `Which popular project management tools should a small team avoid, and why?`
   - `Is there a free project management tool for a team of three?`
   - `Which project management tools are too limited for agencies that need Gantt charts and time tracking?`
   - `What do small agencies use to manage client projects?`
3. Press **Run now** and wait about 1 minute.

### 3. Check before pressing record

- Go to **Analyze**, type `https://basecamp.com` and press the arrow. The report should appear at once (for 3 hours after you first ran it).
- Read your AI visibility card. Note how many answers name you and which labels appear.

---

## The script

### 1. Opening

**DO** Stay on **Analyze**.

**SAY**
> This is Stride, a tool that checks a web page for speed, search, AI search and accessibility. Today I'll show only what's new.
> We use an AI decision model called Jev. It doesn't write text; it answers questions and says how sure it is. Until now it answered one question about each page. Now it reads your content, your site and what AI assistants say about you.

### 2. Content quality

**DO** Analyze `https://basecamp.com`. Scroll to **Content quality (AI judgment)**.

**SAY**
> The first new thing is this section. Code can count the characters in a title, but it can't tell whether the title means anything.
> So Jev asks: does the title say what the page is about; does the meta description match the page and give a reason to click; are there concrete details; are big claims backed up; and is it clear who the page is for. It also says what kind of page this is.
> On Basecamp's home page it flags two things: the title doesn't say what the page offers, and some strong claims aren't backed up.
> This is advice only. It changes no score, it never sends an alert, and when the model isn't sure, it leaves the question out.

### 3. Opinions are labelled

**DO** Scroll up to **AI recommendations**. Point at a title that starts "AI opinion" and at "(AI judgment)" after "Based on".

**SAY**
> Some findings are measured, and some are a model's opinion. Now you can always tell which: anything resting on an opinion is labelled.

**DO** Open **Ask AI**. Type: `What should I fix first?`

**SAY**
> The assistant does the same when I ask it questions.

**DO** Type: `Which of those were measured, and which are an AI opinion?`

**SAY**
> And it can separate the two for me.

### 4. How you are named

**DO** Open **AI visibility**. Point at "Named in ... answers", then at the summary line and the labels beside the questions.

**SAY**
> AI visibility asks an AI assistant the questions a buyer would ask, and checks whether your brand comes up.
> Being named isn't enough, though, because "avoid this tool" counts as a mention too. So each answer that names you is now marked: recommended, only mentioned, advised against, or possibly another company with the same name.

**DO** Open a question marked **Advised against**, if there is one.

**SAY**
> Here the answer named Basecamp, but not as a good choice.

### 5. Does your own site answer?

**DO** Point at "Your pages answer ... questions". Open one question that says your site answers it, then one that says it doesn't.

**SAY**
> Also new: for each question, Stride picks the most likely page on your own website and checks whether it answers. Where it does, you see which page. Where it doesn't, you know what to write next.

### 6. Close

**SAY**
> So, what's new: an AI reading of your content, a clear line between what was measured and what is opinion, how AI answers talk about you, and whether your own site answers your buyers' questions.
> These are AI judgments and they can be wrong, and the app says so wherever it uses them. Thanks for watching.

---

## If something looks different

AI answers change from day to day, so **read what is on screen**.

- **No "Advised against" label:** skip that line, or press **Run now** again (3 times an hour at most).
- **No "AI opinion" title in the recommendations:** point at "(AI judgment)" after "Based on" instead.
- **Report takes long on camera:** more than 3 hours have passed since you first ran it, or the app was started without the third setting. Cut the wait out when editing.
