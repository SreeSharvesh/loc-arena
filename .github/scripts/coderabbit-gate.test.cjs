const assert = require('node:assert/strict');
const { evaluate, report } = require('./coderabbit-gate.cjs');
const review = { user: { login: 'coderabbitai[bot]' }, commit_id: 'latest', body: '' };
const clean = { head: 'latest', status: 'success', description: 'Review completed', reviews: [review], comments: [], unresolved: 0 };
assert.equal(evaluate(clean).ok, true);
assert.equal(evaluate({ ...clean, reviews: [] }).ok, true);
assert.equal(evaluate({ ...clean, description: 'Review approved' }).ok, true);
assert.equal(evaluate({ ...clean, reviews: [{ ...review, state: 'PENDING', body: '**Actionable comments posted: 2**' }] }).ok, true);
assert.equal(evaluate({ ...clean, description: 'Review skipped' }).ok, false);
assert.equal(evaluate({ ...clean, status: undefined, description: undefined }).ok, false);
assert.equal(evaluate({ ...clean, status: 'pending' }).ok, false);
assert.equal(evaluate({ ...clean, status: 'failure' }).ok, false);
assert.equal(evaluate({ ...clean, reviews: [{ ...review, commit_id: 'old', body: '**Actionable comments posted: 2**' }] }).ok, true);
assert.equal(evaluate({ ...clean, reviews: [{ ...review, user: { login: 'human' }, body: '**Actionable comments posted: 2**' }] }).ok, true);
assert.equal(evaluate({ ...clean, reviews: [{ ...review, body: '**Actionable comments posted: 2**' }] }).ok, false);
assert.equal(evaluate({ ...clean, unresolved: 1 }).ok, false);
const finding = { user: review.user, original_commit_id: 'latest' };
assert.equal(evaluate({ ...clean, comments: [finding] }).ok, false);
assert.equal(evaluate({ ...clean, comments: [{ ...finding, original_commit_id: 'old' }] }).ok, true);
assert.equal(evaluate({ ...clean, comments: [{ ...finding, in_reply_to_id: 42 }] }).ok, true);
assert.equal(evaluate({ ...clean, reviews: [{ ...review, body: '**Actionable comments posted: 0**' }] }).ok, true);
// Check runs as CodeRabbit wrote them on pull request 237's head: reviewed, and rate limited.
const check = { name: 'CodeRabbit', app: { slug: 'coderabbitai' }, conclusion: 'success',
  output: { summary: 'Result: Success - Review completed\nRun ID: `c2a53ba2`' } };
assert.equal(evaluate({ ...clean, ...report([], [check]) }).ok, true);
const limited = { ...check, conclusion: 'neutral', output: { summary: 'Result: Rate limited - Review rate limited' } };
assert.equal(evaluate({ ...clean, ...report([], [limited]) }).ok, false);
assert.equal(evaluate({ ...clean, ...report([], [{ ...check, app: { slug: 'github-actions' } }]) }).ok, false);
// A pre-merge check kept as a file reports its own check run: failed or unfinished, it holds the merge.
const docs = { name: 'Docs and index match the code', app: { slug: 'coderabbitai' }, status: 'completed', conclusion: 'success' };
assert.equal(evaluate({ ...clean, ...report([], [check, docs]) }).ok, true);
assert.equal(evaluate({ ...clean, ...report([], [check, { ...docs, conclusion: 'failure' }]) }).ok, false);
assert.equal(evaluate({ ...clean, ...report([], [check, { ...docs, status: 'in_progress', conclusion: null }]) }).ok, false);
assert.equal(evaluate({ ...clean, ...report([], [check, { ...docs, app: { slug: 'github-actions' }, conclusion: 'failure' }]) }).ok, true);
const status = { context: 'CodeRabbit', state: 'success', description: 'Review completed' };
assert.equal(evaluate({ ...clean, ...report([status], []) }).ok, true);
assert.equal(evaluate({ ...clean, ...report([], []) }).ok, false);
console.log('CodeRabbit gate: policy checks passed.');

const fs = require('node:fs');
const path = require('node:path');
const workflow = fs.readFileSync(path.join(__dirname, '../workflows/coderabbit-clean.yml'), 'utf8');
const triggerBlock = workflow.split('\non:\n')[1].split('\npermissions:')[0];
const triggers = [...triggerBlock.matchAll(/^  ([a-z_]+):/gm)].map(match => match[1]);
assert.deepEqual(triggers, ['pull_request_target', 'status', 'check_run', 'issue_comment']);
console.log('Privileged workflow has only trusted refresh triggers.');
