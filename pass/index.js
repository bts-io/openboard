// Uses nothing but Node itself, so no package runs in the job that can prove who it is.
// It never prints a pass, an identity, an address or an error. The log says only how far it got.
const { createCipheriv, createDecipheriv, hkdfSync, randomBytes } = require('node:crypto')
const { appendFileSync, writeFileSync } = require('node:fs')
const { join } = require('node:path')

const env = process.env, pattern = /^[\w-]{43}$/
class Failed extends Error {}

function secret() {
  if (!env.INPUT_KEY || env.INPUT_KEY.length < 43) throw new Failed('the shared secret is missing or too short')
  return Buffer.from(hkdfSync('sha256', env.INPUT_KEY, '', 'code pass v1', 32))
}
// The encrypted pass opens for this repository, this run and its first attempt only.
function place() {
  const { GITHUB_REPOSITORY_ID: repo, GITHUB_RUN_ID: run, GITHUB_RUN_ATTEMPT: attempt } = env
  if (!repo || !run || attempt !== '1') throw new Failed('only the first attempt of a run gets code')
  return Buffer.from(JSON.stringify([repo, run, attempt, 'code']))
}

async function get() {
  const key = secret(), bound = place(), url = `${env.INPUT_HOST.replace(/\/+$/, '')}/tests/job/gate`
  const until = Date.now() + 60000
  for (;;) {
    let status = 0
    try {
      const signal = AbortSignal.timeout(20000)
      const proof = await fetch(`${env.ACTIONS_ID_TOKEN_REQUEST_URL}&audience=${encodeURIComponent(url)}`,
        { headers: { Authorization: `bearer ${env.ACTIONS_ID_TOKEN_REQUEST_TOKEN}` }, redirect: 'error', signal })
      if (proof.ok) {
        const answer = await fetch(url, { method: 'POST', headers: { Authorization: `Bearer ${(await proof.json()).value}` }, redirect: 'error', signal })
        status = answer.status
        const pass = answer.ok && (await answer.json()).pass
        if (typeof pass === 'string' && pattern.test(pass)) {
          const nonce = randomBytes(12), cipher = createCipheriv('aes-256-gcm', key, nonce).setAAD(bound)
          const sealed = Buffer.concat([nonce, cipher.update(pass, 'utf8'), cipher.final(), cipher.getAuthTag()])
          return appendFileSync(env.GITHUB_OUTPUT, `code=${sealed.toString('base64url')}\n`)
        }
      } else status = proof.status
    } catch { /* No answer. The next try says more. */ }
    // This job can be faster than the note that ties its number to its code. That answers 425.
    if (status && status !== 425 && status < 500 || Date.now() + 5000 > until) throw new Failed('no pass for this run')
    await new Promise(done => setTimeout(done, 5000))
  }
}

function open() {
  const key = secret(), bound = place(), sealed = Buffer.from(env.INPUT_CODE ?? '', 'base64url')
  let pass
  try {
    const cipher = createDecipheriv('aes-256-gcm', key, sealed.subarray(0, 12), { authTagLength: 16 })
    cipher.setAAD(bound).setAuthTag(sealed.subarray(-16))
    pass = Buffer.concat([cipher.update(sealed.subarray(12, -16)), cipher.final()]).toString('utf8')
  } catch { /* A wrong secret, another run or a changed text. The answer is the same. */ }
  if (!pass || !pattern.test(pass)) throw new Failed('this pass is not for this run')
  // The next step reads this file, deletes it and only then fetches the code.
  writeFileSync(join(env.RUNNER_TEMP, 'code-pass'), pass, { flag: 'wx', mode: 0o600 })
}

async function main() {
  try {
    if (env.INPUT_DO === 'get') await get()
    else if (env.INPUT_DO === 'open') open()
    else throw new Failed('nothing to do')
    console.log('pass ready')
  } catch (error) {
    console.log(error instanceof Failed ? error.message : 'the pass could not be handed over')
    process.exitCode = 1
  }
}
main()
