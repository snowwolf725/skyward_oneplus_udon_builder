awk 'FNR==4 {print FILENAME ": " $0}' patches/*.patch
