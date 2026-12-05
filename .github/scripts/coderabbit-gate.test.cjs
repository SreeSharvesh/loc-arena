const assert = require('node:assert/strict');
const { blocks, evaluate, expectedChecks, fromCodeRabbit, report } = require('./coderabbit-gate.cjs');
const review = { user: { login: 'coderabbitai[bot]' }, commit_id: 'latest', body: '' };
const clean = { head: 'latest', status: 'success', description: 'Review completed', reviews: [review], comments: [], unresolved: [] };
assert.equal(evaluate(clean).ok, true);
assert.equal(evaluate({ ...clean, reviews: [] }).ok, true);
assert.equal(evaluate({ ...clean, description: 'Review approved' }).ok, true);
assert.equal(evaluate({ ...clean, description: 'Review skipped' }).ok, false);
assert.equal(evaluate({ ...clean, status: undefined, description: undefined }).ok, false);
assert.equal(evaluate({ ...clean, status: 'pending' }).ok, false);
assert.equal(evaluate({ ...clean, status: 'failure' }).ok, false);
// Severity as CodeRabbit heads a finding, in its two formats on this repository's pull requests: only a major or
// critical one, or one whose severity cannot be read, holds the merge.
const minor = '<!-- coderabbit-ai-generated:v1 -->\n\n**<picture><img alt=""></picture> Minor** · **Functional Correctness**';
const major = '**🔒 Security & Privacy** | **🛡️ Detected with Advanced Tier** | **🟠 Major** | **⚡ Quick win**';
assert.deepEqual([minor, major, minor.replace('Minor', 'Critical'), 'Looks wrong.'].map(blocks), [false, true, true, true]);
// A review lists its findings under severity badges.
const badge = severity => `<img width="72" height="16" alt="${severity}" src="https://example.test/${severity}.svg" />`;
assert.equal(evaluate({ ...clean, reviews: [{ ...review, body: badge('Major') + badge('Minor') }] }).ok, false);
assert.equal(evaluate({ ...clean, reviews: [{ ...review, body: badge('Minor') }] }).ok, true);
assert.equal(evaluate({ ...clean, reviews: [{ ...review, body: 'Actionable comments posted: 2' }] }).ok, false);
assert.equal(evaluate({ ...clean, reviews: [{ ...review, state: 'APPROVED', body: 'Looks good.' }] }).ok, true);
assert.equal(evaluate({ ...clean, reviews: [{ ...review, commit_id: 'old', body: badge('Major') }] }).ok, true);
assert.equal(evaluate({ ...clean, reviews: [{ ...review, user: { login: 'human' }, body: badge('Major') }] }).ok, true);
assert.equal(evaluate({ ...clean, reviews: [{ ...review, state: 'PENDING', body: badge('Major') }] }).ok, true);
assert.equal(evaluate({ ...clean, unresolved: [major] }).ok, false);
assert.equal(evaluate({ ...clean, unresolved: [minor] }).ok, true);
const finding = { user: review.user, original_commit_id: 'latest', body: major };
assert.equal(evaluate({ ...clean, comments: [finding] }).ok, false);
assert.equal(evaluate({ ...clean, comments: [{ ...finding, body: minor }] }).ok, true);
assert.equal(evaluate({ ...clean, comments: [{ ...finding, original_commit_id: 'old' }] }).ok, true);
assert.equal(evaluate({ ...clean, comments: [{ ...finding, in_reply_to_id: 42 }] }).ok, true);
// Check runs as CodeRabbit wrote them on pull request 237's head: reviewed, and rate limited.
const check = { name: 'CodeRabbit', app: { slug: 'coderabbitai' }, conclusion: 'success',
  output: { summary: 'Result: Success - Review completed\nRun ID: `c2a53ba2`' } };
assert.equal(evaluate({ ...clean, ...report([], [check]) }).ok, true);
const limited = { ...check, conclusion: 'neutral', output: { summary: 'Result: Rate limited - Review rate limited' } };
assert.equal(evaluate({ ...clean, ...report([], [limited]) }).ok, false);
assert.equal(evaluate({ ...clean, ...report([], [{ ...check, app: { slug: 'github-actions' } }]) }).ok, false);
// A pre-merge check kept as a file reports its own check run, "CodeRabbit / <identity>", titled with its name, as
// CodeRabbit wrote it on pull request 506's head: failed or unfinished, it holds the merge; inconclusive or a
// warning does not; and a check the folder holds that never reported holds it too, whatever else reported.
const docs = { name: 'CodeRabbit / cd701b572dfd', app: { slug: 'coderabbitai' }, status: 'completed',
  conclusion: 'success', output: { title: 'Docs and index match the code' } };
const required = ['Docs and index match the code'];
const withDocs = (run, expected = required) => evaluate({ ...clean, ...report([], [check, run].filter(Boolean)),
  expected });
assert.equal(withDocs(docs).ok, true);
assert.equal(withDocs({ ...docs, conclusion: 'failure' }).ok, false);
assert.equal(withDocs({ ...docs, status: 'in_progress', conclusion: null }).ok, false);
assert.equal(withDocs({ ...docs, conclusion: 'action_required' }).ok, true);
assert.equal(withDocs({ ...docs, conclusion: 'neutral' }).ok, true);
assert.equal(withDocs(null).ok, false);
assert.match(withDocs(null).reason, /Docs and index match the code/);
assert.equal(withDocs(null, []).ok, true);
assert.equal(withDocs({ ...docs, name: 'CodeRabbit / 0a1b2c3d4e5f', output: { title: 'Another check' } }).ok, false);
assert.equal(withDocs({ ...docs, app: { slug: 'github-actions' } }).ok, false);
assert.equal(withDocs({ ...docs, name: 'gates', conclusion: 'failure' }, []).ok, true);
const status = { context: 'CodeRabbit', state: 'success', description: 'Review completed' };
assert.equal(evaluate({ ...clean, ...report([status], []) }).ok, true);
assert.equal(evaluate({ ...clean, ...report([], []) }).ok, false);
// The checks expected are the folder's files that post a check run, by name, else by id.
const os = require('node:os');
const folder = require('node:fs').mkdtempSync(require('node:path').join(os.tmpdir(), 'checks-'));
const write = (name, head) => require('node:fs').writeFileSync(require('node:path').join(folder, name), `---\n${head}\n---\n\nFail if.\n`);
write('a.md', 'id: a\nname: Docs and index match the code\nmode: error');
write('b.md', 'id: b\nmode: off');
write('c.md', 'id: c\nreport: coderabbit');
write('d.md', 'id: d\nenabled: false');
write('e.md', 'id: e-check');
write('f.md', "id: f\nmode: off # disabled for now");
write('g.md', "id: g\nname: 'Checks # and hashes'  # quoted");
write('README.md', 'id: readme');
assert.deepEqual(expectedChecks(folder).sort(), ['Checks # and hashes', 'Docs and index match the code', 'e-check']);
assert.deepEqual(expectedChecks(require('node:path').join(folder, 'missing')), []);
// A recheck follows CodeRabbit's status or any check run its app wrote, and nothing else.
assert.equal(fromCodeRabbit('check_run', { check_run: { app: { slug: 'coderabbitai' } } }), true);
assert.equal(fromCodeRabbit('check_run', { check_run: { app: { slug: 'github-actions' } } }), false);
assert.equal(fromCodeRabbit('status', { context: 'CodeRabbit' }), true);
assert.equal(fromCodeRabbit('status', { context: 'ci' }), false);
console.log('CodeRabbit gate: policy checks passed.');

const fs = require('node:fs');
const path = require('node:path');
const workflow = fs.readFileSync(path.join(__dirname, '../workflows/coderabbit-clean.yml'), 'utf8');
const triggerBlock = workflow.split('\non:\n')[1].split('\npermissions:')[0];
const triggers = [...triggerBlock.matchAll(/^  ([a-z_]+):/gm)].map(match => match[1]);
assert.deepEqual(triggers, ['pull_request_target', 'status', 'check_run', 'issue_comment']);
assert.match(workflow, /github\.event\.check_run\.app\.slug == 'coderabbitai'/);
console.log('Privileged workflow has only trusted refresh triggers.');
