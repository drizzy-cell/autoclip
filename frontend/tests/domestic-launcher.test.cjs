const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const ts = require('typescript')
const { runInSandbox } = require('./vm-sandbox.cjs')

function load() {
  const calls = []
  const exports = {}
  const file = path.resolve(__dirname, '../src/features/studio/domesticLauncher.ts')
  const code = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText
  runInSandbox(code, {
    exports,
    require: id => {
      assert.equal(id, './platformRegistry')
      return { creatorUploadUrl: () => 'https://creator.example/upload' }
    },
  })
  return { launchDomesticPublish: exports.launchDomesticPublish, calls }
}

test('browser download is initiated synchronously before async caption work and awaited before opening creator page', async () => {
  const { launchDomesticPublish } = load()
  let finishCaption
  const calls = []
  const pending = launchDomesticPublish({
    strategyId: 'test',
    caption: 'caption',
    desktop: false,
    copyCaption: () => {
      calls.push('copy-start')
      return new Promise(resolve => { finishCaption = () => { calls.push('copy-finish'); resolve(true) } })
    },
    saveVideo: async () => { calls.push('unexpected-save'); return '' },
    revealVideo: async () => { calls.push('unexpected-reveal') },
    downloadInBrowser: () => {
      calls.push('download-opened-synchronously')
      return Promise.resolve().then(() => calls.push('download-ready'))
    },
    openCreatorPage: async () => { calls.push('creator-page-opened') },
  })

  assert.deepEqual(calls, ['download-opened-synchronously', 'copy-start'])
  finishCaption()
  const result = await pending
  assert.deepEqual(calls, [
    'download-opened-synchronously',
    'copy-start',
    'copy-finish',
    'download-ready',
    'creator-page-opened',
  ])
  assert.equal(result.mode, 'browser')
  assert.equal(result.copied, true)
})

test('desktop launch does not trigger browser download', async () => {
  const { launchDomesticPublish } = load()
  const calls = []
  await launchDomesticPublish({
    strategyId: 'test',
    caption: '',
    desktop: true,
    copyCaption: async () => false,
    saveVideo: async () => { calls.push('save'); return '/tmp/clip.mp4' },
    revealVideo: async () => calls.push('reveal'),
    downloadInBrowser: () => calls.push('browser-download'),
    openCreatorPage: async () => calls.push('creator-page'),
  })
  assert.deepEqual(calls, ['save', 'reveal', 'creator-page'])
})
