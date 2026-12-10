name=Stress test (dev filesystem)
exec=/usr/bin/oyster-dev stress-ng --cpu 1 --vm 1 --vm-bytes 32M --timeout 30s --metrics-brief
mode=text
timeout=90
about=stress-ng CPU and memory for 30 s; needs the development filesystem
