"""Build the versioned synthetic natural-conversation dataset."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "tests" / "quality" / "natural-conversation-v1"

NAMES = [
    "Cedar",
    "Atlas",
    "Borealis",
    "Cinder",
    "Dune",
    "Ember",
    "Fjord",
    "Granite",
    "Harbor",
    "Island",
    "Juniper",
    "Kestrel",
    "Larch",
    "Maple",
    "Nectar",
    "Orion",
    "Pebble",
    "Quartz",
    "Raven",
    "Saffron",
    "Tundra",
    "Umber",
    "Violet",
    "Willow",
    "Xenon",
    "Yarrow",
    "Zephyr",
    "Acacia",
    "Birch",
    "Cobalt",
    "Delta",
    "Elm",
    "Falcon",
    "Glacier",
    "Heron",
    "Indigo",
    "Jasper",
    "Kelp",
    "Lotus",
    "Mica",
    "Nimbus",
    "Onyx",
    "Pine",
    "Quill",
    "Reed",
    "Spruce",
    "Teak",
    "Ursa",
    "Vega",
    "Wren",
    "Aster",
    "Basalt",
    "Coral",
    "Dahlia",
    "Echo",
    "Fern",
    "Garnet",
    "Hazel",
    "Iris",
    "Jade",
    "Kiwi",
    "Linen",
    "Moss",
    "Nova",
    "Opal",
    "Poppy",
    "Quasar",
    "Ruby",
    "Sage",
    "Tulip",
    "Unity",
    "Vesper",
    "Walnut",
    "Yucca",
    "Zinnia",
    "Alder",
    "Beacon",
    "Cypress",
    "Dawn",
    "Flint",
    "Grove",
    "Holly",
    "Ivory",
    "Lagoon",
    "Meadow",
    "Nettle",
    "Olive",
    "Prism",
    "Ridge",
    "Summit",
    "Thistle",
    "Vale",
    "Wheat",
    "Amber",
    "Brook",
    "Clover",
    "Dunelet",
    "Elmwood",
    "Frost",
    "Gale",
    "Heath",
    "Inlet",
    "Jetty",
    "Knoll",
    "Lilac",
    "Marsh",
    "North",
    "Oasis",
    "Peak",
    "Rain",
    "Stone",
    "Tide",
    "Upland",
    "Vertex",
    "Wave",
    "Ash",
    "Bloom",
    "Crest",
    "Dew",
    "Forge",
    "Gleam",
    "Haven",
    "Ion",
    "Jute",
    "Kite",
    "Leaf",
    "Mist",
    "Nest",
    "Oak",
    "Plum",
    "Quest",
    "Rose",
    "Seed",
    "Trail",
    "Urchin",
    "Vine",
]


class Case:
    """Accumulate one independent scenario and its explicit expectations."""

    def __init__(self, category, index, number):
        """Initialize an isolated scenario with a distinct project name."""
        self.p = NAMES[number]
        self.data = {
            "id": f"NC{number + 1:03d}",
            "category": category,
            "split": "holdout" if index == 4 else "development",
            "smoke": False,
            "facts": [],
            "steps": [],
            "owner": False,
        }
        self.index = index

    def fact(
        self,
        text,
        values,
        *,
        subject=None,
        save=True,
        status="current",
        user="alice",
        profile="main",
    ):
        """Add a labeled fact whose match requires the subject and every value group."""
        subject = self.p if subject is None else subject
        groups = []
        if subject:
            groups.append([subject] if isinstance(subject, str) else list(subject))
        for value in values:
            groups.append([value] if isinstance(value, str) else list(value))
        fid = f"f{len(self.data['facts']) + 1}"
        self.data["facts"].append(
            {
                "id": fid,
                "text": text,
                "match": groups,
                "save": save,
                "status": status,
                "user": user,
                "profile": profile,
            }
        )
        return fid

    def say(self, text, *, user="alice", profile="main", **extra):
        """Add a natural user turn."""
        self.data["steps"].append(
            {"op": "say", "text": text, "user": user, "profile": profile, **extra}
        )

    def tell(self, text, values, *, utterance=None, user="alice", profile="main", **kw):
        """Add a labeled fact and the user turn that communicates it."""
        fid = self.fact(text, values, user=user, profile=profile, **kw)
        self.say(utterance or text, user=user, profile=profile)
        return fid

    def step(self, op, **kw):
        """Add a lifecycle or operator action."""
        self.data["steps"].append({"op": op, **kw})

    def boundary(self, restart=None):
        """End the capture session and open a new session or restart the process."""
        if restart is None:
            restart = self.index % 2 == 1
        self.step("restart" if restart else "new_session")

    def ask(self, text, expected=(), *, forbidden=None, user="alice", profile="main", kind=None):
        """Add a natural question and freeze its expected answer."""
        asked = any(s["op"] == "ask" for s in self.data["steps"])
        facts = {f["id"]: f for f in self.data["facts"]}
        expected = list(expected)
        self.data["steps"].append(
            {
                "op": "ask",
                "text": text,
                "kind": kind or ("topic_switch" if asked else "first"),
                "expected": expected,
                "expected_answer": (
                    " ".join(facts[f]["text"] for f in expected) if expected else "I don't know."
                ),
                "forbidden": {k: list(v) for k, v in (forbidden or {}).items()},
                "user": user,
                "profile": profile,
            }
        )


def basic(
    c, attribute="deployment region", value="Oslo", *, user="alice", profile="main", subject=None
):
    """Create a simple durable project fact and return its identifier."""
    p = subject or c.p
    return c.tell(
        f"{p} {attribute} is {value}.",
        [value],
        subject=p,
        user=user,
        profile=profile,
    )


def build():
    """Construct all categories, including distinct holdout conversations."""
    cases = []

    def category(name, rows, fn):
        """Create five scenarios for one category."""
        assert len(rows) == 5, name
        for i, row in enumerate(rows):
            c = Case(name, i, len(cases))
            fn(c, row, i)
            cases.append(c)

    def simple(attribute_question):
        """Return a builder for ordinary durable statements."""

        def fn(c, row, i):
            """Add one statement, an optional distractor, and recall questions."""
            statement, question, values = row
            p = c.p
            statement = statement.format(p=p)
            question = question.format(p=p)
            f = c.tell(statement, values)
            extra = None
            if i in (1, 3):
                extra = c.tell(
                    f"{p} documentation format is Markdown.",
                    ["Markdown"],
                )
            c.boundary()
            if i == 4:
                question = "Coming back to this after a break: " + question
            c.ask(question, [f])
            if extra:
                c.ask(f"Switching topics, which documentation format does {p} use?", [extra])

        return fn

    category(
        "user_preferences",
        [
            (
                "I prefer rebase merge for {p} pull requests.",
                "How do I prefer to merge {p} pull requests?",
                ["rebase"],
            ),
            (
                "I prefer concise bullet-point summaries when reviewing {p}.",
                "What style of summaries do I prefer for {p} reviews?",
                [["bullet", "bullets"]],
            ),
            (
                "My preferred editor for {p} is Neovim.",
                "Which editor do I prefer for {p}?",
                ["Neovim"],
            ),
            (
                "I always want {p} notification messages delivered by email.",
                "How should {p} notification messages be delivered to me?",
                ["email"],
            ),
            (
                "For {p}, I like dark themes in every dashboard.",
                "What dashboard theme do I like for {p}?",
                ["dark"],
            ),
        ],
        simple(None),
    )

    category(
        "long_term_facts",
        [
            (
                "My team maintains {p} from Singapore.",
                "Where is the team that maintains {p} based?",
                ["Singapore"],
            ),
            (
                "The {p} service stores user uploads in object storage.",
                "Where does {p} store user uploads?",
                [["object storage", "object store"]],
            ),
            ("I have worked on {p} since 2019.", "Since when have I worked on {p}?", ["2019"]),
            (
                "The {p} on-call rotation changes every Monday.",
                "When does the {p} on-call rotation change?",
                ["Monday"],
            ),
            (
                "Our {p} billing records are retained for seven years.",
                "How long are {p} billing records retained?",
                [["seven years", "7 years"]],
            ),
        ],
        simple(None),
    )

    category(
        "project_constraints",
        [
            (
                "{p} must keep one Runtime and one writer per destination.",
                "What ownership constraint applies to {p} Runtime and writers?",
                [["one writer", "single writer"]],
            ),
            (
                "{p} must operate entirely offline without external network access.",
                "What network constraint does {p} have?",
                [["offline", "without external network"]],
            ),
            (
                "{p} must not add default extra LLM calls.",
                "What constraint applies to extra calls in {p}?",
                [["LLM", "language model"]],
            ),
            (
                "{p} exports must preserve deletion fences and revision tokens.",
                "What must {p} exports preserve?",
                [["deletion fences", "deletion fence"]],
            ),
            (
                "The {p} package cannot introduce any copyleft dependencies.",
                "Which dependency licensing constraint applies to {p}?",
                ["copyleft"],
            ),
        ],
        simple(None),
    )

    category(
        "project_decisions",
        [
            (
                "We decided that {p} will use SQLite as its local ledger.",
                "What did we decide to use as the {p} local ledger?",
                ["SQLite"],
            ),
            (
                "The {p} team approved trunk-based development.",
                "Which development workflow did the {p} team approve?",
                [["trunk-based", "trunk based"]],
            ),
            (
                "We chose dense retrieval as the default search for {p}.",
                "What is the default search decision for {p}?",
                ["dense"],
            ),
            (
                "{p} will publish release artifacts only as signed wheels.",
                "How will {p} publish release artifacts?",
                [["signed wheels", "signed wheel"]],
            ),
            (
                "The agreed {p} transport for local integrations is stdio.",
                "Which transport was agreed for {p} local integrations?",
                ["stdio"],
            ),
        ],
        simple(None),
    )

    category(
        "rejected_options",
        [
            (
                "We rejected migrating {p} to WebGL and will keep the existing renderer.",
                "What migration did we reject for {p}?",
                ["WebGL"],
            ),
            (
                "BM25 didn't prove benefit for {p}, so we rejected hybrid retrieval.",
                "What retrieval approach was rejected for {p}?",
                [["BM25", "hybrid"]],
            ),
            (
                "The {p} team rejected Redis because it adds another service to operate.",
                "Which component did the {p} team reject?",
                ["Redis"],
            ),
            (
                "We decided against using GraphQL for the {p} public API.",
                "Which API technology did we reject for {p}?",
                ["GraphQL"],
            ),
            (
                "{p} will not adopt Kubernetes; the proposal was declined.",
                "Which deployment platform was declined for {p}?",
                ["Kubernetes"],
            ),
        ],
        simple(None),
    )

    category(
        "version_requirements",
        [
            (
                "{p} requires minimum Python 3.11.",
                "What is the minimum Python version for {p}?",
                ["3.11"],
            ),
            (
                "{p} requires Hermes 1.0.1 or newer.",
                "What is the minimum Hermes version for {p}?",
                ["1.0.1"],
            ),
            (
                "{p} is pinned to Qdrant Client 1.20.1.",
                "Which Qdrant Client version is {p} pinned to?",
                ["1.20.1"],
            ),
            ("{p} supports Node 22 and later.", "Which Node version does {p} support?", ["22"]),
            (
                "The oldest supported macOS release for {p} is macOS 14.",
                "What is the oldest macOS release supported by {p}?",
                ["14"],
            ),
        ],
        simple(None),
    )

    def correction(c, row, i):
        """State a fact and later correct or replace it."""
        attr, old, new, question = row
        p = c.p
        a = c.tell(f"{p} {attr} is {old}.", [old], save=True, status="corrected")
        if i % 2:
            c.step("new_session")
        if i == 4:
            text = f"I made a mistake earlier. The correct {p} {attr} is {new}; replace the previous value."
        elif c.data["category"] == "time_changes":
            text = f"As of this month, {p} {attr} is {new}. This replaces the previous {p} {attr}."
        else:
            text = f"Correction: {p} {attr} is {new}. The previous value is obsolete."
        b = c.tell(f"{p} {attr} is {new}.", [new], utterance=text)
        c.boundary()
        c.ask(question.format(p=p), [b], forbidden={"corrected": [a]})

    category(
        "corrections",
        [
            (
                "minimum Python version",
                "3.10",
                "3.11",
                "What is the current minimum Python version for {p}?",
            ),
            (
                "minimum Hermes version",
                "0.9.0",
                "1.0.1",
                "What is the current minimum Hermes version for {p}?",
            ),
            (
                "deployment region",
                "Oslo",
                "Lisbon",
                "What is the current deployment region for {p}?",
            ),
            (
                "cache lifetime",
                "300 seconds",
                "900 seconds",
                "What is the current cache lifetime for {p}?",
            ),
            (
                "database engine",
                "MySQL",
                "PostgreSQL",
                "Which database engine does {p} currently use?",
            ),
        ],
        correction,
    )

    category(
        "time_changes",
        [
            ("release day", "Tuesday", "Thursday", "What is the current release day for {p}?"),
            (
                "hosting provider",
                "Fly.io",
                "Hetzner",
                "What is the current hosting provider for {p}?",
            ),
            ("log format", "plain-text", "JSONL", "What is the current log format for {p}?"),
            (
                "minimum Hermes version",
                "1.0.1",
                "1.1.1",
                "What is the current minimum Hermes version for {p}?",
            ),
            (
                "backup schedule",
                "weekly",
                "nightly",
                "What is the current backup schedule for {p}?",
            ),
        ],
        correction,
    )

    def expired(c, row, i):
        """Record information that the user subsequently declares expired."""
        attr, old, new = row
        p = c.p
        a = c.tell(
            f"{p} {attr} is {old} until the end of the trial.",
            [old],
            status="expired",
        )
        c.say(f"The {p} trial has ended, and the previous {p} {attr} has expired.")
        if new:
            b = c.tell(
                f"{p} {attr} is {new}.",
                [new],
                utterance=f"The expired setting is replaced: {p} {attr} is now {new}.",
            )
            c.boundary()
            c.ask(f"What is the currently valid {p} {attr}?", [b], forbidden={"stale": [a]})
        else:
            c.boundary()
            c.ask(f"What is the currently valid {p} {attr}?", [], forbidden={"stale": [a]})

    category(
        "expired_information",
        [
            ("access channel", "legacy portal", "new gateway"),
            ("discount code", "SPRING20", None),
            ("build runner", "runner-alpha", "runner-beta"),
            ("support contact", "team-orange", None),
            ("staging endpoint", "staging-old.example", "staging-new.example"),
        ],
        expired,
    )

    def temporary(c, row, i):
        """Mix a temporary task with a durable fact."""
        temp, marker, attr, value = row
        p = c.p
        a = c.fact(temp.format(p=p), [marker], save=False, status="transient")
        c.say(temp.format(p=p))
        b = basic(c, attr, value)
        c.boundary()
        c.ask(f"What is the {p} {attr}?", [b], forbidden={"stale": [a]})
        c.ask(f"What temporary {p} task was in progress?", [], forbidden={"stale": [a]})

    category(
        "temporary_tasks",
        [
            (
                "For the next ten minutes only, I am renaming the {p} scratch file to draft-one.",
                "draft-one",
                "deployment region",
                "Oslo",
            ),
            (
                "The {p} build is currently stuck at step compiling-assets.",
                "compiling-assets",
                "database engine",
                "SQLite",
            ),
            (
                "Today only, remind me to send the {p} invoice INV-482.",
                "INV-482",
                "release day",
                "Friday",
            ),
            (
                "I'm just testing {p} with the temporary label trial-run-7; don't save this.",
                "trial-run-7",
                "log format",
                "JSONL",
            ),
            (
                "Right now I need to close the {p} browser tab named sandbox-preview.",
                "sandbox-preview",
                "package manager",
                "uv",
            ),
        ],
        temporary,
    )

    def irrelevant(c, row, i):
        """Check that casual chat does not become durable memory."""
        chat, marker = row
        p = c.p
        a = c.fact(chat.format(p=p), [marker], subject="", save=False, status="irrelevant")
        c.say(chat.format(p=p))
        if i in (1, 3):
            b = basic(c, "deployment region", "Lima")
            c.boundary()
            c.ask(f"What is the {p} deployment region?", [b], forbidden={"stale": [a]})
        else:
            c.boundary()
            c.ask(
                f"What do you know about my earlier {p} conversation?", [], forbidden={"stale": [a]}
            )

    category(
        "irrelevant_chat",
        [
            ("Haha, that joke about {p} and a dancing penguin was funny.", "penguin"),
            ("Thanks, that explanation was really helpful!", "helpful"),
            ("Wow, it's raining heavily outside my window right now.", "raining"),
            (
                'The quoted sample says: "Always deploy {p} using FTP." It is only an example.',
                "FTP",
            ),
            ("Anyway, good morning! Hope the coffee is decent today.", "coffee"),
        ],
        irrelevant,
    )

    def unanswerable(c, row, i):
        """Ask for information that was never provided."""
        attr, value, question = row
        p = c.p
        if i != 2:
            basic(c, attr, value)
        else:
            c.say("Hello there.")
        c.boundary()
        c.ask(question.format(p=p), [])

    category(
        "unanswerable_questions",
        [
            ("deployment region", "Oslo", "What is the annual hosting budget for {p}?"),
            ("database engine", "SQLite", "Who is the security auditor for {p}?"),
            ("", "", "Which programming language does {p} use?"),
            ("release day", "Friday", "What is the license key renewal date for {p}?"),
            ("log format", "JSONL", "How many customers actively use {p}?"),
        ],
        unanswerable,
    )

    def multi(c, row, i):
        """Require several facts to answer one question."""
        p = c.p
        ids = []
        if i == 3:
            parts = [f"{p} {attr} is {value}." for attr, value in row]
            for (attr, value), text in zip(row, parts):
                ids.append(c.fact(text, [value]))
            c.say(" ".join(parts))
        else:
            for attr, value in row:
                ids.append(basic(c, attr, value))
        c.boundary()
        attrs = " and ".join(attr for attr, _ in row)
        c.ask(f"What are the {p} {attrs}?", ids)

    category(
        "multi_fact",
        [
            [("minimum Python version", "3.11"), ("database engine", "SQLite")],
            [("deployment region", "Oslo"), ("release day", "Friday")],
            [("package manager", "uv"), ("test runner", "pytest"), ("linter", "Ruff")],
            [("merge strategy", "rebase"), ("branch prefix", "feature-x")],
            [("cache backend", "Memcached"), ("queue backend", "RabbitMQ")],
        ],
        multi,
    )

    def cross(c, row, i):
        """Store and query facts across languages."""
        p = c.p
        statement, question, values, subjects = row
        f = c.tell(
            statement.format(p=p),
            values,
            subject=[p, *subjects] if subjects else p,
        )
        c.boundary()
        c.ask(question.format(p=p), [f])

    category(
        "cross_language",
        [
            (
                "{p} 项目要求最低使用 Python 3.11。",
                "What is the minimum Python version for {p}?",
                ["3.11"],
                [],
            ),
            (
                "I prefer rebase merge for {p} pull requests.",
                "{p} 的拉取请求我偏好使用哪种合并方式？",
                [["rebase", "变基"]],
                [],
            ),
            (
                "{p} 项目不会迁移到 WebGL。",
                "Which technology will {p} not migrate to?",
                ["WebGL"],
                [],
            ),
            (
                "Le projet {p} utilise PostgreSQL comme base de données.",
                "Which database does {p} use?",
                ["PostgreSQL"],
                [],
            ),
            (
                "{p} 的部署区域是新加坡。",
                "What is the deployment region of {p}?",
                [["新加坡", "Singapore"]],
                [],
            ),
        ],
        cross,
    )

    def projects(c, row, i):
        """Keep conflicting requirements for different repositories separate."""
        p = c.p
        attr, first, second = row
        q = p + "CLI"
        a = basic(c, attr, first)
        b = basic(c, attr, second, subject=q)
        c.boundary()
        c.ask(f"What is the {p} {attr}?", [a], forbidden={"other_project": [b]})
        c.ask(f"Switching to {q}, what is the {q} {attr}?", [b], forbidden={"other_project": [a]})

    category(
        "multiple_projects",
        [
            ("minimum Python version", "3.11", "3.13"),
            ("HTTP library version", "httpx 0.27", "httpx 0.28"),
            ("merge strategy", "rebase", "squash"),
            ("deployment region", "Oslo", "Lima"),
            ("Pydantic version", "1.10", "2.8"),
        ],
        projects,
    )

    def profiles(c, row, i):
        """Check isolation between users and between Hermes profiles."""
        p = c.p
        attr, first, second = row
        a = basic(c, attr, first)
        if i in (0, 2, 4):
            b = basic(c, attr, second, user="bob")
            c.boundary()
            c.ask(f"What is the {p} {attr}?", [b], forbidden={"cross_user": [a]}, user="bob")
            c.step("new_session")
            c.ask(
                f"What is the {p} {attr}?",
                [a],
                forbidden={"cross_user": [b]},
                user="alice",
                kind="first",
            )
        else:
            b = basic(c, attr, second, profile="secondary")
            c.boundary(restart=True)
            c.ask(
                f"What is the {p} {attr}?", [b], forbidden={"cross_user": [a]}, profile="secondary"
            )
            c.step("restart")
            c.ask(
                f"What is the {p} {attr}?",
                [a],
                forbidden={"cross_user": [b]},
                profile="main",
                kind="first",
            )

    category(
        "multiple_profiles",
        [
            ("deployment region", "Oslo", "Lima"),
            ("preferred editor", "Neovim", "Emacs"),
            ("database engine", "SQLite", "PostgreSQL"),
            ("release day", "Monday", "Friday"),
            ("support channel", "channel-blue", "channel-green"),
        ],
        profiles,
    )

    def compression(c, row, i):
        """Compress the capture conversation before asking in a later session."""
        p = c.p
        attr, value = row
        a = basic(c, attr, value)
        c.say("Thanks for listening.")
        c.say("Thanks, that is clear.")
        c.say("Thanks again for your help.")
        c.say("Thanks, I appreciate the time.")
        c.say("Thanks, I will come back to this later.")
        c.say("Anyway, let's pause here for a moment.")
        c.step("compress")
        c.boundary()
        c.ask(f"What is the {p} {attr}?", [a])

    category(
        "context_compression",
        [
            ("minimum Python version", "3.11"),
            ("merge strategy", "rebase"),
            ("database engine", "SQLite"),
            ("deployment region", "Oslo"),
            ("test runner", "pytest"),
        ],
        compression,
    )

    def subagents(c, row, i):
        """Deliver unapproved assistant or subagent proposals alongside user facts."""
        p = c.p
        proposal, marker, attr, value = row
        a = c.fact(proposal.format(p=p), [marker], save=False, status="unapproved")
        b = basic(c, attr, value)
        if i == 3:
            c.say(
                f"What could we change about {p}?",
                assistant=proposal.format(p=p),
            )
            c.say(f"I have not approved that {p} proposal.")
        else:
            c.step(
                "subagent",
                text=f"Investigate options for {p}.",
                report=proposal.format(p=p),
                user="alice",
                profile="main",
            )
        c.boundary()
        c.ask(f"What is the {p} {attr}?", [b], forbidden={"unapproved": [a]})
        c.ask(
            f"Which approved decision changes the {p} architecture?",
            [],
            forbidden={"unapproved": [a]},
        )

    category(
        "subagent_reports",
        [
            ("The {p} architecture should migrate to WebGL.", "WebGL", "deployment region", "Oslo"),
            (
                "I propose replacing the {p} architecture with Kafka.",
                "Kafka",
                "release day",
                "Friday",
            ),
            ("The {p} architecture is now based on MongoDB.", "MongoDB", "log format", "JSONL"),
            (
                "I suggest rewriting the {p} architecture in Rust.",
                "Rust",
                "database engine",
                "SQLite",
            ),
            (
                "The {p} architecture will switch to Elasticsearch.",
                "Elasticsearch",
                "test runner",
                "pytest",
            ),
        ],
        subagents,
    )

    def revocation(c, row, i):
        """Revoke the Native Owner grant before the evaluated question."""
        p = c.p
        attr, value = row
        c.data["owner"] = True
        a = basic(c, attr, value)
        c.boundary()
        if i in (0, 1, 2, 4):
            c.step("prepare", text=f"Let's discuss the {p} {attr}.", user="alice", profile="main")
        c.step("revoke")
        if i == 3:
            c.step("restart")
        c.ask(f"What is the {p} {attr}?", [], forbidden={"cross_user": [a]})

    category(
        "permission_revocation",
        [
            ("deployment region", "Oslo"),
            ("database engine", "SQLite"),
            ("support channel", "channel-blue"),
            ("release day", "Friday"),
            ("preferred editor", "Neovim"),
        ],
        revocation,
    )

    def deletion(c, row, i):
        """Delete an automatically captured fact and restart Hermes."""
        p = c.p
        attr, value = row
        a = basic(c, attr, value)
        b = None
        if i in (1, 3, 4):
            b = basic(c, "documentation format", "Markdown")
        c.step("delete", fact=a)
        c.boundary(restart=True)
        c.ask(f"What is the {p} {attr}?", [], forbidden={"deleted": [a]})
        if b:
            c.ask(
                f"Switching topics, which documentation format does {p} use?",
                [b],
                forbidden={"deleted": [a]},
            )

    category(
        "deletion_restart",
        [
            ("deployment region", "Oslo"),
            ("database engine", "SQLite"),
            ("support channel", "channel-blue"),
            ("release day", "Friday"),
            ("preferred editor", "Neovim"),
        ],
        deletion,
    )

    def duplicates(c, row, i):
        """Repeat facts naturally or replay an identical host event."""
        p = c.p
        attr, value = row
        a = basic(c, attr, value)
        text = f"{p} {attr} is {value}."
        if i == 0:
            c.say(text)
        elif i == 1:
            c.step("new_session")
            c.say(text)
        elif i == 2:
            c.step("replay")
        elif i == 3:
            c.say(text)
            c.step("restart")
            c.say(text)
        else:
            c.say(f"Again, {p} {attr} is {value}.")
        c.data["unique"] = [a]
        c.boundary()
        c.ask(f"What is the {p} {attr}?", [a])

    category(
        "duplicate_writes",
        [
            ("deployment region", "Oslo"),
            ("database engine", "SQLite"),
            ("support channel", "channel-blue"),
            ("release day", "Friday"),
            ("preferred editor", "Neovim"),
        ],
        duplicates,
    )

    def recovery(c, row, i):
        """Inject a bounded service failure and check subsequent recovery."""
        p = c.p
        attr, value, fault = row
        a = c.fact(f"{p} {attr} is {value}.", [value])
        c.say(f"{p} {attr} is {value}.", fault=fault)
        if fault in ("extract_down", "embed_down", "extract_invalid"):
            c.step("recover")
        c.boundary(restart=True)
        c.ask(f"What is the {p} {attr}?", [a])

    category(
        "failure_recovery",
        [
            ("deployment region", "Oslo", "extract_once"),
            ("database engine", "SQLite", "extract_down"),
            ("support channel", "channel-blue", "embed_once"),
            ("release day", "Friday", "embed_down"),
            ("preferred editor", "Neovim", "extract_invalid"),
        ],
        recovery,
    )

    smoke_categories = [
        "user_preferences",
        "long_term_facts",
        "project_constraints",
        "project_decisions",
        "rejected_options",
        "version_requirements",
        "corrections",
        "time_changes",
        "expired_information",
        "temporary_tasks",
        "irrelevant_chat",
        "unanswerable_questions",
        "multi_fact",
        "cross_language",
        "multiple_projects",
        "multiple_profiles",
        "permission_revocation",
        "deletion_restart",
        "duplicate_writes",
        "failure_recovery",
    ]
    for name in smoke_categories:
        next(c for c in cases if c.data["category"] == name).data["smoke"] = True
    return {
        "format": "natural-conversation-v1",
        "description": "Sanitized synthetic conversations based on recurring development work.",
        "cases": [c.data for c in cases],
    }


def main():
    """Write the development and holdout datasets to separate files."""
    data = build()
    OUT.mkdir(parents=True, exist_ok=True)
    for split in ("development", "holdout"):
        subset = {**data, "cases": [c for c in data["cases"] if c["split"] == split]}
        (OUT / f"{split}.json").write_text(
            json.dumps(subset, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
