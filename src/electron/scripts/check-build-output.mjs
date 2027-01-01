import { existsSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const scriptDir = dirname(fileURLToPath(import.meta.url))
const electronRoot = resolve(scriptDir, '..')
const mainDir = resolve(electronRoot, 'out/main')

const requiredOutputs = [
  resolve(mainDir, 'index.js'),
  resolve(mainDir, '../preload/index.js'),
  resolve(mainDir, '../renderer/index.html')
]

const missing = requiredOutputs.filter((filePath) => !existsSync(filePath))

if (missing.length > 0) {
  process.stderr.write(`Missing Electron build outputs:\n${missing.join('\n')}\n`)
  process.exit(1)
}
