import { useCallback, useEffect, useState } from "react";
import {
  Briefcase,
  Check,
  Copy,
  IndianRupee,
  Mail,
  Plus,
  Share2,
  Sparkles,
  Trash2,
} from "lucide-react";
import { orbitApi } from "../services/api";
import type {
  EmailDraft,
  FreelanceLead,
  IncomeEntry,
  SocialAccount,
  SocialPost,
} from "../types/orbit";

export function EmailView() {
  const [drafts, setDrafts] = useState<EmailDraft[]>([]);
  const [toAddress, setToAddress] = useState("");
  const [recipientName, setRecipientName] = useState("");
  const [purpose, setPurpose] = useState("");
  const [tone, setTone] = useState("professional");
  const [category, setCategory] = useState("outreach");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setDrafts(await orbitApi.listEmailDrafts());
  }, []);

  useEffect(() => {
    load().catch(() => {});
  }, [load]);

  const handleGenerate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!purpose.trim()) return;
    setBusy(true);
    try {
      await orbitApi.generateEmail({
        purpose,
        to_address: toAddress,
        recipient_name: recipientName,
        tone,
        category,
        language: "en",
        context: "",
      });
      setPurpose("");
      load();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="h-full flex flex-col gap-4 overflow-y-auto pr-1">
      <div className="hud-panel rounded-2xl p-5">
        <div className="flex items-center gap-2 mb-3">
          <Mail className="w-5 h-5 text-cyan-300" />
          <div>
            <h2 className="text-base font-semibold text-slate-100">Email & Reply Assistant</h2>
            <p className="text-xs text-slate-400">
              Draft outreach, replies, and follow-ups safely. Nothing is sent without explicit approval.
            </p>
          </div>
        </div>

        <form onSubmit={handleGenerate} className="grid grid-cols-1 md:grid-cols-12 gap-2.5">
          <input
            value={recipientName}
            onChange={(e) => setRecipientName(e.target.value)}
            placeholder="Recipient name"
            className="md:col-span-3 hud-card rounded-xl px-3 py-2 text-sm text-slate-100 outline-none"
          />
          <input
            value={toAddress}
            onChange={(e) => setToAddress(e.target.value)}
            placeholder="client@company.com"
            className="md:col-span-3 hud-card rounded-xl px-3 py-2 text-sm text-slate-100 outline-none"
          />
          <select
            value={category}
            onChange={(e) => setCategory(e.target.value)}
            className="md:col-span-3 hud-card rounded-xl px-3 py-2 text-xs text-slate-200 outline-none"
          >
            <option value="outreach">Cold Outreach</option>
            <option value="reply">Reply</option>
            <option value="follow_up">Follow-up</option>
            <option value="general">General</option>
          </select>
          <select
            value={tone}
            onChange={(e) => setTone(e.target.value)}
            className="md:col-span-3 hud-card rounded-xl px-3 py-2 text-xs text-slate-200 outline-none"
          >
            <option value="professional">Professional</option>
            <option value="friendly">Friendly</option>
            <option value="concise">Concise</option>
            <option value="persuasive">Persuasive</option>
          </select>
          <input
            value={purpose}
            onChange={(e) => setPurpose(e.target.value)}
            placeholder="Describe what this email should say..."
            className="md:col-span-9 hud-card rounded-xl px-3.5 py-2.5 text-sm text-slate-100 outline-none focus:border-cyan-400/50"
          />
          <button
            type="submit"
            disabled={busy}
            className="md:col-span-3 bg-cyan-500/20 hover:bg-cyan-500/30 border border-cyan-400/40 text-cyan-100 rounded-xl px-3 py-2.5 text-sm font-medium flex items-center justify-center gap-1.5"
          >
            <Sparkles className="w-4 h-4" /> {busy ? "Drafting..." : "Generate Draft"}
          </button>
        </form>
        {note && <p className="mt-2.5 text-xs text-emerald-300">{note}</p>}
      </div>

      <div className="space-y-3">
        {drafts.map((d) => (
          <div key={d.id} className="hud-panel rounded-2xl p-4 space-y-2.5">
            <div className="flex items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-semibold text-slate-100">{d.subject}</h3>
                <p className="text-[11px] font-mono text-slate-400">
                  TO: {d.to_address || "unspecified"} · {d.category.toUpperCase()} · {d.status.toUpperCase()}
                </p>
              </div>
              <div className="flex items-center gap-2">
                <button
                  onClick={() => navigator.clipboard?.writeText(`Subject: ${d.subject}\n\n${d.body}`)}
                  className="hud-card px-2.5 py-1.5 rounded-lg text-xs text-slate-300 hover:text-cyan-200 flex items-center gap-1"
                >
                  <Copy className="w-3.5 h-3.5" /> Copy
                </button>
                {d.status === "draft" && (
                  <button
                    onClick={async () => {
                      const res = await orbitApi.approveEmail(d.id);
                      setNote(res.note);
                      load();
                    }}
                    className="bg-emerald-500/20 border border-emerald-400/40 px-2.5 py-1.5 rounded-lg text-xs text-emerald-200 flex items-center gap-1"
                  >
                    <Check className="w-3.5 h-3.5" /> Approve
                  </button>
                )}
                <button
                  onClick={() => orbitApi.deleteEmail(d.id).then(load)}
                  className="text-slate-500 hover:text-rose-400 p-1"
                >
                  <Trash2 className="w-4 h-4" />
                </button>
              </div>
            </div>
            <pre className="whitespace-pre-wrap font-sans text-xs text-slate-300 bg-black/25 rounded-xl p-3">
              {d.body}
            </pre>
          </div>
        ))}
      </div>
    </div>
  );
}

export function FreelanceView() {
  const [leads, setLeads] = useState<FreelanceLead[]>([]);
  const [income, setIncome] = useState<IncomeEntry[]>([]);
  const [clientName, setClientName] = useState("");
  const [projectTitle, setProjectTitle] = useState("");
  const [budget, setBudget] = useState("25000");
  const [source, setSource] = useState("LinkedIn");
  const [proposal, setProposal] = useState("");
  const [incomeSource, setIncomeSource] = useState("");
  const [incomeAmt, setIncomeAmt] = useState("");

  const load = useCallback(async () => {
    const [l, i] = await Promise.all([orbitApi.listLeads(), orbitApi.listIncome()]);
    setLeads(l);
    setIncome(i);
  }, []);

  useEffect(() => {
    load().catch(() => {});
  }, [load]);

  const totalReceived = income
    .filter((i) => i.status === "received")
    .reduce((sum, i) => sum + i.amount_inr, 0);

  const handleAddLead = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!clientName.trim()) return;
    await orbitApi.createLead({
      client_name: clientName,
      company: "",
      contact_email: "",
      source,
      project_title: projectTitle || "Custom AI / Web Build",
      budget_inr: Number(budget) || 0,
      score: 75,
      notes: "",
    });
    setClientName("");
    setProjectTitle("");
    load();
  };

  const handleAddIncome = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!incomeSource.trim() || !incomeAmt) return;
    await orbitApi.addIncome({
      source: incomeSource,
      description: "Freelance milestone",
      amount_inr: Number(incomeAmt) || 0,
      status: "received",
    });
    setIncomeSource("");
    setIncomeAmt("");
    load();
  };

  return (
    <div className="h-full flex flex-col gap-4 overflow-y-auto pr-1">
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        <div className="hud-panel rounded-2xl p-4">
          <p className="text-[10px] font-mono text-cyan-300">SIDE INCOME RECEIVED</p>
          <p className="text-2xl font-semibold text-emerald-300 mt-1 flex items-center gap-1">
            <IndianRupee className="w-5 h-5" />
            {totalReceived.toLocaleString("en-IN")}
          </p>
        </div>
        <div className="hud-panel rounded-2xl p-4">
          <p className="text-[10px] font-mono text-cyan-300">ACTIVE LEADS</p>
          <p className="text-2xl font-semibold text-slate-100 mt-1">{leads.length}</p>
        </div>
        <div className="hud-panel rounded-2xl p-4">
          <p className="text-[10px] font-mono text-cyan-300">PIPELINE VALUE</p>
          <p className="text-2xl font-semibold text-cyan-200 mt-1">
            ₹{leads.reduce((s, l) => s + l.budget_inr, 0).toLocaleString("en-IN")}
          </p>
        </div>
      </div>

      <div className="hud-panel rounded-2xl p-5 space-y-3">
        <div className="flex items-center gap-2">
          <Briefcase className="w-5 h-5 text-cyan-300" />
          <h2 className="text-base font-semibold text-slate-100">Client Pipeline & Proposal Engine</h2>
        </div>
        <form onSubmit={handleAddLead} className="grid grid-cols-1 md:grid-cols-12 gap-2.5">
          <input
            value={clientName}
            onChange={(e) => setClientName(e.target.value)}
            placeholder="Client / lead name"
            className="md:col-span-3 hud-card rounded-xl px-3 py-2 text-sm text-slate-100 outline-none"
          />
          <input
            value={projectTitle}
            onChange={(e) => setProjectTitle(e.target.value)}
            placeholder="Project scope"
            className="md:col-span-4 hud-card rounded-xl px-3 py-2 text-sm text-slate-100 outline-none"
          />
          <input
            value={budget}
            onChange={(e) => setBudget(e.target.value)}
            placeholder="Budget (₹)"
            className="md:col-span-2 hud-card rounded-xl px-3 py-2 text-sm text-slate-100 outline-none"
          />
          <select
            value={source}
            onChange={(e) => setSource(e.target.value)}
            className="md:col-span-1 hud-card rounded-xl px-2 py-2 text-xs text-slate-200 outline-none"
          >
            <option>LinkedIn</option>
            <option>X</option>
            <option>Upwork</option>
            <option>Referral</option>
          </select>
          <button
            type="submit"
            className="md:col-span-2 bg-cyan-500/20 border border-cyan-400/40 text-cyan-100 rounded-xl px-3 py-2 text-xs font-medium flex items-center justify-center gap-1"
          >
            <Plus className="w-3.5 h-3.5" /> Add Lead
          </button>
        </form>

        <div className="space-y-2">
          {leads.map((lead) => (
            <div key={lead.id} className="hud-card rounded-xl p-3.5 flex flex-wrap items-center justify-between gap-3">
              <div>
                <p className="text-sm font-medium text-slate-100">
                  {lead.client_name} — <span className="text-cyan-200">{lead.project_title}</span>
                </p>
                <p className="text-[11px] font-mono text-slate-400">
                  {lead.source} · ₹{lead.budget_inr.toLocaleString("en-IN")} · SCORE {lead.score}
                </p>
              </div>
              <div className="flex items-center gap-2">
                <select
                  value={lead.status}
                  onChange={(e) => orbitApi.updateLeadStatus(lead.id, e.target.value).then(load)}
                  className="bg-black/30 border border-cyan-500/20 rounded-lg px-2 py-1 text-xs text-slate-200"
                >
                  <option value="lead">Lead</option>
                  <option value="contacted">Contacted</option>
                  <option value="proposal_sent">Proposal Sent</option>
                  <option value="won">Won</option>
                  <option value="lost">Lost</option>
                </select>
                <button
                  onClick={async () => {
                    const res = await orbitApi.generateProposal({
                      lead_id: lead.id,
                      client_name: lead.client_name,
                      project_title: lead.project_title,
                      budget_inr: lead.budget_inr,
                      skills: "React, TypeScript, Python FastAPI, AI Automation",
                      notes: lead.notes,
                    });
                    setProposal(res.proposal);
                    load();
                  }}
                  className="px-2.5 py-1.5 rounded-lg bg-cyan-500/20 border border-cyan-400/35 text-xs text-cyan-200 flex items-center gap-1"
                >
                  <Sparkles className="w-3 h-3" /> Pitch
                </button>
                <button
                  onClick={() => orbitApi.deleteLead(lead.id).then(load)}
                  className="text-slate-500 hover:text-rose-400"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          ))}
        </div>

        {proposal && (
          <div className="rounded-xl border border-cyan-400/30 bg-cyan-500/5 p-4 space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-xs font-mono text-cyan-300">GENERATED PROPOSAL</span>
              <button
                onClick={() => navigator.clipboard?.writeText(proposal)}
                className="text-xs text-slate-300 hover:text-cyan-200 flex items-center gap-1"
              >
                <Copy className="w-3.5 h-3.5" /> Copy
              </button>
            </div>
            <pre className="whitespace-pre-wrap font-sans text-xs text-slate-200">{proposal}</pre>
          </div>
        )}
      </div>

      <div className="hud-panel rounded-2xl p-5 space-y-3">
        <h3 className="text-sm font-semibold text-slate-100">Log Side Income</h3>
        <form onSubmit={handleAddIncome} className="flex flex-wrap gap-2.5">
          <input
            value={incomeSource}
            onChange={(e) => setIncomeSource(e.target.value)}
            placeholder="Client or revenue stream"
            className="flex-1 hud-card rounded-xl px-3 py-2 text-sm text-slate-100 outline-none"
          />
          <input
            value={incomeAmt}
            onChange={(e) => setIncomeAmt(e.target.value)}
            placeholder="Amount (₹)"
            type="number"
            className="w-40 hud-card rounded-xl px-3 py-2 text-sm text-slate-100 outline-none"
          />
          <button
            type="submit"
            className="bg-emerald-500/20 border border-emerald-400/40 text-emerald-200 rounded-xl px-4 py-2 text-xs font-medium"
          >
            Record Income
          </button>
        </form>
        <div className="space-y-1.5">
          {income.map((entry) => (
            <div key={entry.id} className="hud-card rounded-lg px-3 py-2 flex items-center justify-between text-xs">
              <span className="text-slate-200">{entry.source}</span>
              <div className="flex items-center gap-3">
                <span className="font-mono text-emerald-300">₹{entry.amount_inr.toLocaleString("en-IN")}</span>
                <button
                  onClick={() => orbitApi.deleteIncome(entry.id).then(load)}
                  className="text-slate-500 hover:text-rose-400"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

export function SocialView() {
  const [accounts, setAccounts] = useState<SocialAccount[]>([]);
  const [posts, setPosts] = useState<SocialPost[]>([]);
  const [platform, setPlatform] = useState("linkedin");
  const [handle, setHandle] = useState("");
  const [topic, setTopic] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    const [a, p] = await Promise.all([orbitApi.listSocialAccounts(), orbitApi.listSocialPosts()]);
    setAccounts(a);
    setPosts(p);
  }, []);

  useEffect(() => {
    load().catch(() => {});
  }, [load]);

  const handleAddAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!handle.trim()) return;
    await orbitApi.addSocialAccount({ platform, handle, display_name: handle, notes: "" });
    setHandle("");
    load();
  };

  const handleGenerate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!topic.trim()) return;
    setBusy(true);
    try {
      await orbitApi.generateSocialPost({ platform, topic, tone: "insightful", language: "en" });
      setTopic("");
      load();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="h-full flex flex-col gap-4 overflow-y-auto pr-1">
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div className="hud-panel rounded-2xl p-5 space-y-3">
          <div className="flex items-center gap-2">
            <Share2 className="w-4 h-4 text-cyan-300" />
            <h2 className="text-base font-semibold text-slate-100">Social Accounts Registry</h2>
          </div>
          <form onSubmit={handleAddAccount} className="flex gap-2">
            <select
              value={platform}
              onChange={(e) => setPlatform(e.target.value)}
              className="hud-card rounded-xl px-2.5 py-2 text-xs text-slate-200 outline-none"
            >
              <option value="linkedin">LinkedIn</option>
              <option value="x">X / Twitter</option>
              <option value="instagram">Instagram</option>
              <option value="youtube">YouTube</option>
              <option value="github">GitHub</option>
            </select>
            <input
              value={handle}
              onChange={(e) => setHandle(e.target.value)}
              placeholder="@yourhandle"
              className="flex-1 hud-card rounded-xl px-3 py-2 text-sm text-slate-100 outline-none"
            />
            <button
              type="submit"
              className="bg-cyan-500/20 border border-cyan-400/40 text-cyan-100 rounded-xl px-3 py-2 text-xs"
            >
              Link
            </button>
          </form>
          <div className="space-y-1.5">
            {accounts.map((acc) => (
              <div key={acc.id} className="hud-card rounded-lg px-3 py-2 flex items-center justify-between text-xs">
                <span>
                  <span className="font-mono uppercase text-cyan-300">{acc.platform}</span> · {acc.handle}
                </span>
                <button
                  onClick={() => orbitApi.deleteSocialAccount(acc.id).then(load)}
                  className="text-slate-500 hover:text-rose-400"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            ))}
            {accounts.length === 0 && (
              <p className="text-xs text-slate-500">Add your handles to organize drafts and content plans.</p>
            )}
          </div>
        </div>

        <div className="hud-panel rounded-2xl p-5 space-y-3">
          <h2 className="text-base font-semibold text-slate-100">AI Content Studio</h2>
          <form onSubmit={handleGenerate} className="space-y-2.5">
            <textarea
              value={topic}
              onChange={(e) => setTopic(e.target.value)}
              rows={3}
              placeholder="What do you want to post about today? e.g. How I built ORBIT with local AI at ₹0 cost"
              className="w-full hud-card rounded-xl px-3.5 py-2.5 text-sm text-slate-100 outline-none resize-none"
            />
            <button
              type="submit"
              disabled={busy}
              className="w-full bg-cyan-500/20 hover:bg-cyan-500/30 border border-cyan-400/40 text-cyan-100 rounded-xl py-2.5 text-sm font-medium flex items-center justify-center gap-2"
            >
              <Sparkles className="w-4 h-4" /> {busy ? "Generating..." : `Draft ${platform.toUpperCase()} Post`}
            </button>
          </form>
        </div>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {posts.map((post) => (
          <div key={post.id} className="hud-panel rounded-2xl p-4 space-y-2.5">
            <div className="flex items-center justify-between gap-2">
              <span className="text-[10px] font-mono uppercase px-2 py-0.5 rounded-full bg-cyan-500/15 text-cyan-300 border border-cyan-400/25">
                {post.platform} · {post.status}
              </span>
              <div className="flex items-center gap-2">
                <button
                  onClick={() => navigator.clipboard?.writeText(`${post.content}\n\n${post.hashtags}`)}
                  className="text-slate-400 hover:text-cyan-200"
                >
                  <Copy className="w-3.5 h-3.5" />
                </button>
                {post.status === "draft" && (
                  <button
                    onClick={() => orbitApi.updateSocialPostStatus(post.id, "approved").then(load)}
                    className="text-[11px] text-emerald-300 hover:underline"
                  >
                    Approve
                  </button>
                )}
                <button
                  onClick={() => orbitApi.deleteSocialPost(post.id).then(load)}
                  className="text-slate-500 hover:text-rose-400"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
            <p className="text-xs text-slate-200 whitespace-pre-wrap">{post.content}</p>
            <p className="text-[11px] font-mono text-cyan-400/80">{post.hashtags}</p>
          </div>
        ))}
      </div>
    </div>
  );
}
