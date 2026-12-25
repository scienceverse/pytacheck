# The Behaverse `trial` schema

`behaverse-trial-v26.0608.json` is an unchanged copy of the `trial` schema of the Behaverse
Data Model, as metacheck ships it (`inst/schema/`).

- Source: https://github.com/behaverse/schemas (`trial/schema.json`)
- Schema `$id`: `https://behaverse.org/schemas/trial/v26.0608/schema.json`
- Version: 26.0608
- Licence: Creative Commons Attribution 4.0 International (CC BY 4.0,
  https://creativecommons.org/licenses/by/4.0/)
- JSON Schema draft it declares: 2019-09

## How it is used

`convert_behaverse()` (`metacheck/datacheck/behaverse.py`) writes trials (responses, response
times, stimuli) as `TrialData` documents of this schema. `behaverse_validate()`
(`metacheck/datacheck/behaverse_validate.py`) reads the required fields and the types from the
file and checks documents against them. It does not run a JSON Schema library.

## A newer version

Replace the file with the new `trial/schema.json` as `behaverse-trial-v<version>.json`, and
change the version here, in `behaverse_validate.py`, in `behaverse.py` and in `NOTICE`.
