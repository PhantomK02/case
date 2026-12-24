// The faults that can be put in JavaScript and TypeScript files, for sabotage.py.
//
// stdin: {"root": "...", "files": [{"path": "src/a.ts", "lines": [1, 2] | null}]}
// stdout: {"faults": [[path, line, start, end, new, what]], "unread": [[path, why]]}, with byte offsets.
//
// It installs nothing: it reads the code with a parser the repo already has or, if none can, with the one inside Node.
'use strict'
const fs = require('fs')
const path = require('path')
const { createRequire } = require('module')

const COMPARE = { '<': '<=', '<=': '<', '>': '>=', '>=': '>', '===': '!==', '!==': '===', '==': '!=', '!=': '==' }
const ARITHMETIC = { '+': '-', '-': '+', '*': '+', '/': '*' }
const LOGIC = { '&&': '||', '||': '&&' }
const ONLY_TYPES = new Set(['TSTypeAnnotation', 'TSTypeParameterInstantiation', 'TSTypeParameterDeclaration',
  'TSInterfaceDeclaration', 'TSTypeAliasDeclaration', 'TSDeclareFunction', 'TSEnumDeclaration', 'Decorator'])
const TYPED = new Set(['TSAsExpression', 'TSSatisfiesExpression', 'TSTypeAssertion', 'TSNonNullExpression', 'TSInstantiationExpression'])

const isTs = (file) => /\.[cm]?tsx?$/.test(file)
const isJsx = (file) => /\.[jt]sx$/.test(file) || /\.js$/.test(file)

// Each one: (code, file) => ESTree program. It throws if the code does not parse.
function parsers(file) {
  const from = createRequire(file)
  const found = []
  const attempt = (make) => { try { found.push(make()) } catch { /* the repo does not have it */ } }
  attempt(() => {
    const babel = from('@babel/parser')
    return (code) => babel.parse(code, {
      sourceType: 'unambiguous', allowReturnOutsideFunction: true,
      plugins: ['estree', ...(isTs(file) ? ['typescript'] : []), ...(isJsx(file) ? ['jsx'] : []), 'decorators'],
    }).program
  })
  attempt(() => {
    const ts = from('@typescript-eslint/typescript-estree')
    return (code) => ts.parse(code, { range: true, jsx: isJsx(file) })
  })
  for (const name of ['oxc-parser', 'rolldown/utils', 'rolldown/experimental']) {
    attempt(() => {
      let load = from
      if (name.startsWith('rolldown')) { // vitest and vite bring it, but it may not be at hand from the repo
        for (const step of ['vitest', 'vite']) {
          try { load = createRequire(load.resolve(`${step}/package.json`)) } catch { /* not this way */ }
        }
      }
      const { parseSync } = load(name)
      if (typeof parseSync !== 'function') throw new Error('no parser')
      return (code) => {
        const out = parseSync(path.basename(file), code)
        if (out.errors.length) throw new Error(out.errors[0].message)
        return out.program
      }
    })
  }
  attempt(() => {
    const acorn = require('internal/deps/acorn/acorn/dist/acorn') // needs --expose-internals
    const strip = require('module').stripTypeScriptTypes
    if (/x$/.test(file) || (isTs(file) && !strip)) throw new Error('not for this file')
    return (source) => {
      const code = isTs(file) ? strip(source) : source // the types become blanks: nothing moves
      try {
        return acorn.parse(code, { ecmaVersion: 'latest', sourceType: 'module', allowHashBang: true })
      } catch {
        return acorn.parse(code, { ecmaVersion: 'latest', sourceType: 'script', allowHashBang: true, allowReturnOutsideFunction: true })
      }
    }
  })
  return found
}

function span(node) {
  return node.range || [node.start, node.end]
}

function faults(code, program, wanted) {
  const found = []
  const starts = [0]
  for (let i = 0; i < code.length; i++) if (code[i] === '\n') starts.push(i + 1)
  const lineOf = (at) => {
    let low = 0, high = starts.length - 1
    while (low < high) { const mid = (low + high + 1) >> 1; if (starts[mid] <= at) low = mid; else high = mid - 1 }
    return low + 1
  }
  const add = (start, end, text, what) => {
    const line = lineOf(start)
    if (!wanted || wanted.has(line)) found.push({ line, start, end, text, what })
  }
  const swap = (node, table) => {
    const to = table[node.operator]
    if (!to) return
    const from = span(node.left)[1]
    const between = code.slice(from, span(node.right)[0]).replace(/\/\*[^]*?\*\/|\/\/.*/g, (c) => ' '.repeat(c.length))
    const at = between.indexOf(node.operator)
    if (at >= 0) add(from + at, from + at + node.operator.length, to, `\`${node.operator}\` → \`${to}\``)
  }
  const invert = (node) => {
    const [a, b] = span(node)
    add(a, b, `!(${code.slice(a, b)})`, 'condition inverted')
  }
  const nothing = (node) => !node || (node.type === 'Literal' && node.value === null && !node.regex && !node.bigint)
    || (node.type === 'Identifier' && node.name === 'undefined')
  const isText = (node) => node.type === 'TemplateLiteral' || (node.type === 'Literal' && typeof node.value === 'string')
    || (node.type === 'BinaryExpression' && node.operator === '+' && (isText(node.left) || isText(node.right)))
  const visit = (node) => {
    if (!node || typeof node !== 'object') return
    if (Array.isArray(node)) return node.forEach(visit)
    if (typeof node.type !== 'string' || ONLY_TYPES.has(node.type)) return
    if (TYPED.has(node.type)) return visit(node.expression)
    if (/^(Import|ExportAll)/.test(node.type) && node.type !== 'ImportExpression') return
    switch (node.type) {
      case 'BinaryExpression':
        if (!(node.operator === '+' && isText(node))) swap(node, { ...COMPARE, ...ARITHMETIC })
        break
      case 'LogicalExpression':
        swap(node, LOGIC)
        break
      case 'UnaryExpression':
        if (node.operator === '!') {
          const [a, b] = span(node)
          add(a, b, `(${code.slice(a + 1, b)})`, '`!` removed')
        }
        break
      case 'IfStatement': case 'WhileStatement': case 'ConditionalExpression':
        invert(node.test)
        break
      case 'ReturnStatement':
        if (!nothing(node.argument)) add(...span(node.argument), 'undefined', 'returns `undefined`')
        break
      case 'ArrowFunctionExpression':
        if (node.body.type !== 'BlockStatement' && !nothing(node.body)) add(...span(node.body), 'undefined', 'returns `undefined`')
        break
      case 'ExpressionStatement': {
        const call = node.expression.type === 'AwaitExpression' ? node.expression.argument : node.expression
        const [a, b] = span(node.expression)
        if (call.type === 'CallExpression' && call.callee.type !== 'Super' && !/^console\b/.test(code.slice(...span(call)))) {
          add(a, b, 'void 0', 'call removed')
        }
        break
      }
      case 'Literal': {
        const [a, b] = span(node)
        if (typeof node.value === 'boolean') add(a, b, String(!node.value), `\`${node.value}\` → \`${!node.value}\``)
        else if (typeof node.value === 'number' && /^\d+$/.test(code.slice(a, b))) {
          add(a, b, String(node.value + 1), `\`${node.value}\` → \`${node.value + 1}\``)
        }
        break
      }
    }
    for (const key of Object.keys(node)) {
      if (!['type', 'loc', 'range', 'start', 'end', 'parent', 'tokens', 'comments', 'extra', 'errors'].includes(key)) visit(node[key])
    }
  }
  visit(program.body)
  return found
}

function main() {
  const { root, files } = JSON.parse(fs.readFileSync(0, 'utf8'))
  const out = { faults: [], unread: [] }
  for (const { path: name, lines } of files) {
    const file = path.join(root, name)
    const code = fs.readFileSync(file, 'utf8')
    let parse, program, why = 'the repo has no parser for it (@babel/parser, typescript-eslint or a recent vite)'
    for (const each of parsers(file)) {
      try { program = each(code); parse = each; break } catch (error) { why = String(error.message).split('\n')[0] }
    }
    if (!program) { out.unread.push([name, why]); continue }
    const bytes = (at) => Buffer.byteLength(code.slice(0, at))
    const seen = new Set()
    for (const f of faults(code, program, lines && new Set(lines))) {
      const key = `${f.start} ${f.end} ${f.text}`
      if (seen.has(key)) continue
      seen.add(key)
      try { parse(code.slice(0, f.start) + f.text + code.slice(f.end)) } catch { continue }
      out.faults.push([name, f.line, bytes(f.start), bytes(f.end), f.text, f.what])
    }
  }
  process.stdout.write(JSON.stringify(out))
}

main()
