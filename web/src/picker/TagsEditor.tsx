import { useId } from 'react'

import { type Choice, type PageTags, UNKNOWN_LICENSE, type Vocab } from './api'

function without(list: string[], id: string): string[] {
  return list.filter((item) => item !== id)
}

function CheckList({
  legend,
  choices,
  chosen,
  onChange,
}: {
  legend: string
  choices: Choice[]
  chosen: string[]
  onChange: (next: string[]) => void
}) {
  return (
    <fieldset>
      <legend>{legend}</legend>
      <div className="choice-grid">
        {choices.map((choice) => (
          <label
            key={choice.id}
            className="choice"
          >
            <input
              type="checkbox"
              checked={chosen.includes(choice.id)}
              onChange={(e) =>
                onChange(e.target.checked ? [...chosen, choice.id] : without(chosen, choice.id))
              }
            />{' '}
            {choice.label}
            {choice.description && <span className="hint choice-note">{choice.description}</span>}
          </label>
        ))}
      </div>
    </fieldset>
  )
}

/**
 * The tag form: topics, license and safety tags. It only shows the lists it is given and reports
 * changes. What may be saved or approved is the server's call, so nothing here judges the values.
 */
export function TagsEditor({
  vocab,
  value,
  onChange,
}: {
  vocab: Vocab
  value: PageTags
  onChange: (next: PageTags) => void
}) {
  const licenseGroup = useId() // radios need one shared name, and two editors can be on screen

  return (
    <div className="tag-controls">
      <CheckList
        legend="Topics (one or more)"
        choices={vocab.topics}
        chosen={value.topics}
        onChange={(topics) => onChange({ ...value, topics })}
      />

      <fieldset>
        <legend>License (pick one)</legend>
        <div className="choice-grid">
          {vocab.licenses.map((choice) => (
            <label
              key={choice.id}
              className="choice"
            >
              <input
                type="radio"
                name={licenseGroup}
                checked={value.license === choice.id}
                onChange={() => onChange({ ...value, license: choice.id })}
              />{' '}
              {choice.label}
              <span
                className={choice.id === UNKNOWN_LICENSE ? 'choice-note dup' : 'choice-note hint'}
              >
                {choice.description}
              </span>
            </label>
          ))}
        </div>
      </fieldset>

      <CheckList
        legend="Safety tags (any that apply)"
        choices={vocab.safetyTags}
        chosen={value.safetyTags}
        onChange={(safetyTags) => onChange({ ...value, safetyTags })}
      />
    </div>
  )
}
