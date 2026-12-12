// OPTIONAL: lets you see / fix the review drafts in the KOSHALAYA Studio too. Add to the Koshalaya schema (glossaryTypes list).
// The review website and the jobs work without it (the API accepts any document); without it Studio just does not list them.
import {defineType, defineField} from 'sanity'

export const glossaryDraft = defineType({
  name: 'glossaryDraft',
  title: 'Glossary draft (review)',
  type: 'document',
  fields: [
    defineField({name: 'lemma', type: 'string', readOnly: true}),
    defineField({name: 'lemmaRoman', type: 'string', readOnly: true}),
    defineField({name: 'kind', type: 'string', options: {list: ['new', 'add']}, readOnly: true}),
    defineField({name: 'status', type: 'string', options: {list: ['pending', 'approved', 'rejected', 'exported']}}),
    defineField({name: 'entryId', type: 'string', readOnly: true}),
    defineField({name: 'timesUsed', type: 'number', readOnly: true}),
    defineField({name: 'source', type: 'string', readOnly: true}),
    defineField({name: 'reviewedBy', type: 'string', readOnly: true}),
    defineField({name: 'reviewedAt', type: 'datetime', readOnly: true}),
  ],
  preview: {select: {title: 'lemma', subtitle: 'status'}},
})
