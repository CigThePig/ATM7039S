name=Storage benchmark (fio, dev filesystem)
exec=/usr/bin/oyster-dev fio --name=read --filename=/dev/mmcblk0 --readonly --rw=randread --bs=4k --direct=1 --size=64M --runtime=20 --time_based
mode=text
timeout=90
about=fio random reads with --readonly; needs the development filesystem
