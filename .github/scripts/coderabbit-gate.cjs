// Runs only from trusted default-branch code; never execute the pull request's checkout.
const bot = login => login === 'coderabbitai[bot]' || login === 'coderabbitai';

// CodeRabbit posts a review only when it has something to say, so a clean review of the head is its report on that
// commit alone: "Review completed" (not "Review skipped") means it reviewed this one. Approving the pull request
// replaces that description with "Review approved", which also means it did.
const REVIEWED = new Set(['Review completed', 'Review approved']);

// CodeRabbit reports on a commit with a check run whose summary starts "Result: Success - Review completed", or, as
// it did before, with a commit status. Only CodeRabbit's app can write its check run.
// Each pre-merge check kept as a file in .coderabbit/pre-merge-checks/ reports a check run of its own, named
// "CodeRabbit / <identity>". A failed one in error mode concludes `failure`, and one that has not finished holds
// the merge too. A failed one in warning mode concludes `neutral`, one that is inconclusive or could not complete
// `action_required` (which CodeRabbit lets merge), and one that does not apply `skipped`.
const PASSED = new Set(['success', 'neutral', 'action_required', 'skipped']);
const PRE_MERGE = /^CodeRabbit \/ /;

// Only a major or critical finding holds the merge. CodeRabbit heads each finding with its severity in bold
// ("**🟠 Major**", or an icon then "Major**"), and its review lists them under badges (alt="Major"). A finding
// whose severity cannot be read holds the merge too, so a change of format fails closed.
const SEVERITY = /\*\*[^*A-Za-z]*(Critical|Major|Minor|Trivial|Info)\*\*/;
const blocks = body => !['Minor', 'Trivial', 'Info'].includes(SEVERITY.exec((body || '').replace(/<[^>]+>/g, ''))?.[1]);
function report(statuses, checks) {
  const ours = checks.filter(c => c.app?.slug === 'coderabbitai');
  const preMergeRuns = ours.filter(c => PRE_MERGE.test(c.name));
  const preMerge = preMergeRuns.filter(c => c.status !== 'completed' || !PASSED.has(c.conclusion))
    .map(c => c.output?.title || c.name);
  const reported = preMergeRuns.map(c => c.output?.title).filter(Boolean);
  const check = ours.find(c => c.name === 'CodeRabbit');
  const result = /^Result: .*? - (.*)$/m.exec(check?.output?.summary || '');
  if (check) return { status: check.conclusion, description: result?.[1], preMerge, reported };
  const status = statuses.find(s => s.context === 'CodeRabbit');
  return { status: status?.state, description: status?.description, preMerge, reported };
}

// The checks that post a check run, by the title each run carries, its file's `name` (else its `id`): each file in
// the folder that is not off, disabled or reported in the walkthrough alone. Read from the default branch's
// checkout, so a pull request can neither remove one nor have another check stand in for it.
function expectedChecks(directory) {
  const fs = require('node:fs');
  const path = require('node:path');
  if (!fs.existsSync(directory)) return [];
  return fs.readdirSync(directory).filter(file => file.endsWith('.md') && file !== 'README.md').flatMap(file => {
    const head = /^---\n([\s\S]*?)\n---/.exec(fs.readFileSync(path.join(directory, file), 'utf8'))?.[1] || '';
    // A value as YAML writes it: quoted (a # inside kept), or bare up to a trailing comment.
    const field = key => {
      const match = new RegExp(`^${key}:[ \\t]*(?:"([^"]*)"|'([^']*)'|([^#\\n]*?))[ \\t]*(?:#.*)?$`, 'm').exec(head);
      return match ? (match[1] ?? match[2] ?? match[3]) : undefined;
    };
    const posts = field('mode') !== 'off' && field('enabled') !== 'false' && field('report') !== 'coderabbit';
    return posts ? [field('name') || field('id')] : [];
  });
}

// The events that can change the verdict: CodeRabbit's commit status, or any check run its app wrote.
function fromCodeRabbit(eventName, payload) {
  if (eventName === 'status') return payload.context === 'CodeRabbit';
  if (eventName === 'check_run') return payload.check_run?.app?.slug === 'coderabbitai';
  return true;
}

function evaluate({ head, status, description, reviews, comments, unresolved, preMerge = [], reported = [],
  expected = [] }) {
  if (status !== 'success' || !REVIEWED.has(description)) {
    return { ok: false, reason: 'CodeRabbit has not completed a review of the latest commit.' };
  }
  const current = reviews.filter(r => bot(r.user.login) && r.commit_id === head && r.state !== 'PENDING');
  // A review's text lists its findings under severity badges; text with none that can be read holds the merge.
  const flagged = current.some(r => r.state !== 'APPROVED' && (r.body || '').trim()
    && (/alt="(Critical|Major)"/.test(r.body) || !/alt="(Minor|Trivial|Info)"/.test(r.body)));
  const inline = comments.filter(c => bot(c.user.login) && !c.in_reply_to_id && c.original_commit_id === head
    && blocks(c.body));
  if (flagged || inline.length) {
    return { ok: false, reason: 'Latest-commit review has major or critical findings; fix them and obtain a fresh review.' };
  }
  const open = unresolved.filter(blocks).length;
  if (open) return { ok: false, reason: `${open} major or critical CodeRabbit review thread(s) remain unresolved.` };
  if (preMerge.length) return { ok: false, reason: `Pre-merge check(s) not passed: ${preMerge.join(', ')}.` };
  const missing = expected.filter(name => !reported.includes(name));
  if (missing.length) return { ok: false, reason: `Pre-merge check(s) not reported on this commit: ${missing.join(', ')}.` };
  return { ok: true, reason: 'Fresh CodeRabbit review: no major or critical finding open.' };
}

async function run({ github, context }) {
  const repo = context.repo;
  let pulls = context.payload.pull_request ? [context.payload.pull_request] : [];
  if (context.eventName === 'status' || context.eventName === 'check_run') {
    const sha = context.payload.sha ?? context.payload.check_run?.head_sha;
    if (!fromCodeRabbit(context.eventName, context.payload)) return;
    pulls = await github.paginate(github.rest.repos.listPullRequestsAssociatedWithCommit, {
      ...repo, commit_sha: sha, per_page: 100,
    });
    pulls = pulls.filter(p => p.state === 'open' && p.head.sha === sha);
  }
  if (context.eventName === 'issue_comment') {
    if (!context.payload.issue?.pull_request || context.payload.comment?.body !== '/recheck-coderabbit') return;
    pulls = [(await github.rest.pulls.get({ ...repo, pull_number: context.payload.issue.number })).data];
  }
  for (const pull of pulls.filter(p => p.state === 'open')) {
    const number = pull.number;
    const head = (await github.rest.pulls.get({ ...repo, pull_number: number })).data.head.sha;
    let result;
    try {
      const [reviews, comments, statuses, checks] = await Promise.all([
        github.paginate(github.rest.pulls.listReviews, { ...repo, pull_number: number, per_page: 100 }),
        github.paginate(github.rest.pulls.listReviewComments, { ...repo, pull_number: number, per_page: 100 }),
        github.paginate(github.rest.repos.listCommitStatusesForRef, { ...repo, ref: head, per_page: 100 }),
        github.paginate(github.rest.checks.listForRef, { ...repo, ref: head, filter: 'latest', per_page: 100 }),
      ]);
      const unresolved = [];
      let cursor = null;
      do {
        const response = await github.graphql(`query($owner:String!,$repo:String!,$number:Int!,$cursor:String) {
          repository(owner:$owner,name:$repo) { pullRequest(number:$number) {
            reviewThreads(first:100,after:$cursor) { pageInfo { hasNextPage endCursor }
              nodes { isResolved comments(first:1) { nodes { author { login } body } } }
            }
          } }
        }`, { owner: repo.owner, repo: repo.repo, number, cursor });
        const threads = response.repository.pullRequest.reviewThreads;
        const open = threads.nodes.filter(t => !t.isResolved && bot(t.comments.nodes[0]?.author?.login));
        unresolved.push(...open.map(t => t.comments.nodes[0].body));
        cursor = threads.pageInfo.hasNextPage ? threads.pageInfo.endCursor : null;
      } while (cursor);
      result = evaluate({ head, ...report(statuses, checks), reviews, comments, unresolved,
        expected: expectedChecks('.coderabbit/pre-merge-checks') });
    } catch {
      result = { ok: false, reason: 'Could not verify CodeRabbit metadata; retry this check.' };
    }
    await github.rest.checks.create({ ...repo, name: 'CodeRabbit clean review', head_sha: head,
      status: 'completed', conclusion: result.ok ? 'success' : 'failure',
      output: { title: result.ok ? 'Clean review' : 'Clean review required', summary: result.reason } });
  }
}

module.exports = { blocks, evaluate, expectedChecks, fromCodeRabbit, report, run };
