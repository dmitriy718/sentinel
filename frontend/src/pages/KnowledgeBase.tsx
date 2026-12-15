import { useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import {
  AlertTriangle,
  ArrowRight,
  BookOpen,
  CheckCircle2,
  ChevronRight,
  Clock3,
  Info,
  LockKeyhole,
  Search,
  ShieldCheck,
  X,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import {
  articleSearchText,
  knowledgeArticles,
  knowledgeCategories,
  type KnowledgeArticle,
  type KnowledgeBlock,
  type KnowledgeTone,
} from '@/content/knowledgeBase';

const toneStyles: Record<
  KnowledgeTone,
  { icon: typeof Info; border: string; surface: string; text: string }
> = {
  info: {
    icon: Info,
    border: 'border-blue-500/20',
    surface: 'bg-blue-500/[0.06]',
    text: 'text-blue-300',
  },
  success: {
    icon: CheckCircle2,
    border: 'border-emerald-500/20',
    surface: 'bg-emerald-500/[0.06]',
    text: 'text-emerald-300',
  },
  warning: {
    icon: AlertTriangle,
    border: 'border-amber-500/20',
    surface: 'bg-amber-500/[0.06]',
    text: 'text-amber-300',
  },
  security: {
    icon: LockKeyhole,
    border: 'border-violet-500/20',
    surface: 'bg-violet-500/[0.06]',
    text: 'text-violet-300',
  },
};

function Block({ block }: { block: KnowledgeBlock }) {
  switch (block.type) {
    case 'paragraph':
      return <p className="text-[15px] leading-7 text-slate-300">{block.text}</p>;

    case 'bullets':
      return (
        <ul className="space-y-2.5">
          {block.items.map((item) => (
            <li key={item} className="flex gap-3 text-[15px] leading-6 text-slate-300">
              <span className="mt-2 h-1.5 w-1.5 flex-shrink-0 rounded-full bg-horizon-500" />
              <span>{item}</span>
            </li>
          ))}
        </ul>
      );

    case 'steps':
      return (
        <ol className="space-y-3">
          {block.items.map((item, index) => (
            <li key={item} className="flex gap-3 text-[15px] leading-6 text-slate-300">
              <span className="flex h-7 w-7 flex-shrink-0 items-center justify-center rounded-full border border-horizon-500/25 bg-horizon-500/10 font-display text-xs font-bold text-horizon-400">
                {index + 1}
              </span>
              <span className="pt-0.5">{item}</span>
            </li>
          ))}
        </ol>
      );

    case 'callout': {
      const style = toneStyles[block.tone];
      const Icon = style.icon;
      return (
        <div className={cn('rounded-xl border p-4', style.border, style.surface)}>
          <div className="flex items-start gap-3">
            <Icon className={cn('mt-0.5 h-5 w-5 flex-shrink-0', style.text)} />
            <div>
              <p className={cn('text-sm font-semibold', style.text)}>{block.title}</p>
              <p className="mt-1.5 text-sm leading-6 text-slate-300">{block.text}</p>
            </div>
          </div>
        </div>
      );
    }

    case 'table':
      return (
        <div className="overflow-x-auto rounded-xl border border-slate-700/60">
          <table className="min-w-full divide-y divide-slate-700/60 text-left text-sm">
            <thead className="bg-slate-950/50">
              <tr>
                {block.columns.map((column) => (
                  <th
                    key={column}
                    className="whitespace-nowrap px-4 py-3 font-display text-xs font-semibold uppercase tracking-wider text-slate-400"
                  >
                    {column}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800 bg-slate-900/20">
              {block.rows.map((row) => (
                <tr key={row.join('|')}>
                  {row.map((cell, index) => (
                    <td
                      key={`${index}-${cell}`}
                      className={cn(
                        'px-4 py-3 align-top leading-6 text-slate-300',
                        index === 0 && 'font-medium text-slate-100',
                      )}
                    >
                      {cell}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );

    case 'flow':
      return (
        <div className="rounded-2xl border border-slate-700/50 bg-slate-950/30 p-4">
          {block.title && (
            <p className="mb-4 section-label text-slate-500">{block.title}</p>
          )}
          <div className="grid gap-2 lg:grid-cols-[repeat(auto-fit,minmax(120px,1fr))]">
            {block.items.map((item, index) => (
              <div key={item.title} className="flex min-w-0 items-stretch gap-2">
                <div className="min-w-0 flex-1 rounded-xl border border-slate-700/60 bg-slate-900/60 p-3">
                  <p className="font-display text-sm font-semibold text-horizon-400">
                    {item.title}
                  </p>
                  <p className="mt-1.5 text-xs leading-5 text-slate-400">{item.description}</p>
                </div>
                {index < block.items.length - 1 && (
                  <ArrowRight className="hidden h-4 w-4 flex-shrink-0 self-center text-slate-600 lg:block" />
                )}
              </div>
            ))}
          </div>
        </div>
      );

    case 'comparison':
      return (
        <div className="grid gap-3 md:grid-cols-2">
          {block.items.map((item) => (
            <div
              key={item.title}
              className="rounded-xl border border-slate-700/60 bg-slate-900/40 p-4"
            >
              <p className="section-label text-horizon-500">{item.kicker}</p>
              <h4 className="mt-1 font-display text-base font-semibold text-white">{item.title}</h4>
              <p className="mt-2 text-sm leading-6 text-slate-400">{item.description}</p>
              <ul className="mt-3 space-y-1.5">
                {item.points.map((point) => (
                  <li key={point} className="flex gap-2 text-xs leading-5 text-slate-300">
                    <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 flex-shrink-0 text-emerald-500" />
                    {point}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      );
  }
}

function ArticleView({
  article,
  onSelect,
}: {
  article: KnowledgeArticle;
  onSelect: (articleId: string) => void;
}) {
  const related = (article.related ?? [])
    .map((id) => knowledgeArticles.find((candidate) => candidate.id === id))
    .filter((candidate): candidate is KnowledgeArticle => Boolean(candidate));

  return (
    <article className="min-w-0 animate-fade-in">
      <div className="border-b border-slate-800 pb-6">
        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
          <span>Knowledge Base</span>
          <ChevronRight className="h-3 w-3" />
          <span>
            {knowledgeCategories.find((category) => category.id === article.category)?.label}
          </span>
          {article.availability && (
            <span className="ml-auto rounded-full border border-slate-700 bg-slate-900 px-2.5 py-1 text-slate-400">
              {article.availability}
            </span>
          )}
        </div>
        <h1 className="mt-4 max-w-3xl font-display text-3xl font-bold tracking-tight text-white md:text-4xl">
          {article.title}
        </h1>
        <p className="mt-3 max-w-3xl text-base leading-7 text-slate-400">
          {article.description}
        </p>
        <div className="mt-4 flex items-center gap-2 text-xs text-slate-500">
          <Clock3 className="h-3.5 w-3.5" />
          {article.readTime} minute read
          <span className="text-slate-700">•</span>
          Reviewed for Sentinel 3.0
        </div>
      </div>

      <div className="mt-7 grid gap-8 xl:grid-cols-[minmax(0,1fr)_190px]">
        <div className="min-w-0 space-y-10">
          {article.sections.map((section) => (
            <section key={section.id} id={section.id} className="scroll-mt-6">
              <h2 className="font-display text-xl font-semibold text-slate-100">
                {section.title}
              </h2>
              <div className="mt-4 space-y-4">
                {section.blocks.map((block, index) => (
                  <Block key={`${section.id}-${block.type}-${index}`} block={block} />
                ))}
              </div>
            </section>
          ))}

          {related.length > 0 && (
            <section className="border-t border-slate-800 pt-7">
              <p className="section-label">Continue learning</p>
              <div className="mt-3 grid gap-3 md:grid-cols-2">
                {related.map((item) => (
                  <button
                    key={item.id}
                    onClick={() => onSelect(item.id)}
                    className="group rounded-xl border border-slate-700/60 bg-slate-900/30 p-4 text-left transition hover:border-horizon-500/30 hover:bg-horizon-500/[0.03]"
                  >
                    <p className="text-sm font-medium text-slate-200 group-hover:text-horizon-400">
                      {item.title}
                    </p>
                    <p className="mt-1 text-xs leading-5 text-slate-500">{item.description}</p>
                  </button>
                ))}
              </div>
            </section>
          )}
        </div>

        <aside className="hidden xl:block">
          <div className="sticky top-6 rounded-xl border border-slate-800 bg-slate-950/30 p-4">
            <p className="section-label">On this page</p>
            <nav className="mt-3 space-y-2">
              {article.sections.map((section) => (
                <a
                  key={section.id}
                  href={`#${section.id}`}
                  className="block text-xs leading-5 text-slate-500 transition hover:text-horizon-400"
                >
                  {section.title}
                </a>
              ))}
            </nav>
          </div>
        </aside>
      </div>
    </article>
  );
}

export default function KnowledgeBase() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState<string>('all');
  const requestedArticle = searchParams.get('article');
  const selected =
    knowledgeArticles.find((article) => article.id === requestedArticle) ??
    knowledgeArticles[0];

  const filteredArticles = useMemo(() => {
    const normalizedQuery = query.trim().toLowerCase();
    return knowledgeArticles.filter((article) => {
      const categoryMatch = category === 'all' || article.category === category;
      const queryMatch = !normalizedQuery || articleSearchText(article).includes(normalizedQuery);
      return categoryMatch && queryMatch;
    });
  }, [category, query]);

  const selectArticle = (articleId: string) => {
    setSearchParams({ article: articleId });
  };

  return (
    <div className="animate-fade-in space-y-6">
      <header className="relative overflow-hidden rounded-2xl border border-horizon-500/15 bg-gradient-to-br from-slate-900 via-slate-900 to-horizon-950/30 p-6 md:p-8">
        <div className="pointer-events-none absolute -right-16 -top-24 h-64 w-64 rounded-full bg-horizon-500/[0.07] blur-3xl" />
        <div className="relative max-w-3xl">
          <div className="flex items-center gap-2 text-horizon-400">
            <ShieldCheck className="h-5 w-5" />
            <span className="section-label text-horizon-400">Sentinel Learning Center</span>
          </div>
          <h1 className="mt-3 font-display text-3xl font-bold text-white md:text-4xl">
            Knowledge Base
          </h1>
          <p className="mt-3 text-sm leading-6 text-slate-400 md:text-base">
            Product guidance for confident operators—from the first camera connection to
            evidence review, AI model decisions, edge performance, and secure administration.
          </p>
          <label className="relative mt-6 block max-w-2xl">
            <Search className="pointer-events-none absolute left-4 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              className="input-field h-12 pl-11 pr-11"
              placeholder="Search features, controls, models, cameras, or troubleshooting..."
              aria-label="Search the Knowledge Base"
            />
            {query && (
              <button
                onClick={() => setQuery('')}
                className="absolute right-3 top-1/2 -translate-y-1/2 rounded-md p-1 text-slate-500 hover:text-slate-200"
                aria-label="Clear Knowledge Base search"
              >
                <X className="h-4 w-4" />
              </button>
            )}
          </label>
          <div className="mt-4 flex flex-wrap gap-x-5 gap-y-2 text-xs text-slate-500">
            <span>{knowledgeArticles.length} in-depth guides</span>
            <span>{knowledgeCategories.length} learning paths</span>
            <span>Searches article text, controls, and common questions</span>
          </div>
        </div>
      </header>

      <div className="grid gap-6 lg:grid-cols-[300px_minmax(0,1fr)]">
        <aside className="min-w-0 space-y-4">
          <div className="glass-card p-3">
            <p className="section-label px-2 py-1.5">Browse by topic</p>
            <button
              onClick={() => setCategory('all')}
              className={cn(
                'mt-1 flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm transition',
                category === 'all'
                  ? 'bg-horizon-500/10 text-horizon-400'
                  : 'text-slate-400 hover:bg-white/[0.03] hover:text-slate-200',
              )}
            >
              All guides
              <span className="text-xs text-slate-600">{knowledgeArticles.length}</span>
            </button>
            {knowledgeCategories.map((item) => {
              const count = knowledgeArticles.filter(
                (article) => article.category === item.id,
              ).length;
              return (
                <button
                  key={item.id}
                  onClick={() => setCategory(item.id)}
                  className={cn(
                    'flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm transition',
                    category === item.id
                      ? 'bg-horizon-500/10 text-horizon-400'
                      : 'text-slate-400 hover:bg-white/[0.03] hover:text-slate-200',
                  )}
                >
                  <span>{item.label}</span>
                  <span className="text-xs text-slate-600">{count}</span>
                </button>
              );
            })}
          </div>

          <div className="max-h-[420px] space-y-1 overflow-y-auto rounded-xl border border-slate-800 bg-slate-950/20 p-2">
            {filteredArticles.length === 0 ? (
              <div className="px-3 py-8 text-center">
                <BookOpen className="mx-auto h-6 w-6 text-slate-700" />
                <p className="mt-2 text-sm text-slate-500">No guide matches that search.</p>
                <button
                  onClick={() => {
                    setQuery('');
                    setCategory('all');
                  }}
                  className="mt-2 text-xs text-horizon-400"
                >
                  Clear filters
                </button>
              </div>
            ) : (
              filteredArticles.map((article) => (
                <button
                  key={article.id}
                  onClick={() => selectArticle(article.id)}
                  className={cn(
                    'w-full rounded-lg px-3 py-2.5 text-left transition',
                    selected.id === article.id
                      ? 'bg-slate-800/80 text-white'
                      : 'text-slate-400 hover:bg-slate-900 hover:text-slate-200',
                  )}
                >
                  <span className="block text-sm font-medium">{article.title}</span>
                  <span className="mt-0.5 block text-[11px] text-slate-600">
                    {article.readTime} min
                  </span>
                </button>
              ))
            )}
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-950/30 p-4">
            <p className="text-sm font-medium text-slate-300">Need system evidence?</p>
            <p className="mt-1 text-xs leading-5 text-slate-500">
              Platform administrators can export a sanitized support bundle from Settings
              without including footage, credentials, plates, or biometric records.
            </p>
            <Link
              to="/settings"
              className="mt-3 inline-flex items-center gap-1 text-xs font-medium text-horizon-400"
            >
              Open Settings <ChevronRight className="h-3 w-3" />
            </Link>
          </div>
        </aside>

        <div
          role="region"
          aria-label="Article content"
          className="min-w-0 rounded-2xl border border-slate-800 bg-slate-950/20 p-5 md:p-8"
        >
          <ArticleView article={selected} onSelect={selectArticle} />
        </div>
      </div>
    </div>
  );
}
