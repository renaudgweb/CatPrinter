#!/bin/bash

current_path=$(dirname "$(readlink -f "$0")")

sudo aplay -D plughw:Headphones -q "$current_path/Sound/start.wav"
