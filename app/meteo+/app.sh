#!/bin/bash

cd "$(dirname "$0")" || exit 1

txt=$(<acars.txt)

curl --location -X POST --form-string "text=$txt" --form 'feed=100' 'localhost:5000'
