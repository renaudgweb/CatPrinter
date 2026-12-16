#!/usr/bin/env python3
"""Print every line received on a USB serial port."""
import sys
from time import sleep

import requests
import serial


def main():
  ser = serial.Serial('/dev/ttyACM0', 9600)
  while True:
    data = ser.readline()
    if data:
      data = data.decode('ascii', errors='replace')
      sleep(0.5)
      print(data)
      requests.post('http://localhost:5000', data={'text': data, 'size': '18'}, timeout=60)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print(' -> Interrupted')
        sys.exit(0)
