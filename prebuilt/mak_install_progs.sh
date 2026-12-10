set -x

# Run from prebuilt/; pano_progfpga is a submodule at the top of this repo
PREBUILT_DIR=`pwd`
PROG_FPGA_DIR=${PREBUILT_DIR}/../pano_progfpga

# Build patch_progfpga and make the patched/ copies of the stock installers
make -C ${PROG_FPGA_DIR} || exit 1

make_install() {
    if [ ${1} == "c" ];then
        PATCH_OPTION=c
        FILE=pano-g2-c
        FPGA_TYPE=lx100
    elif [ ${1} == "b" ];then
        PATCH_OPTION=2
        FILE=pano-g2
        FPGA_TYPE=lx150
    else
        exit
    fi
    bitparse -i BIT -o BIN -O ${FILE}.bin ${FILE}.bit
    (cd ${PROG_FPGA_DIR};./patch_progfpga -$PATCH_OPTION -m ${PREBUILT_DIR}/${FILE}.bin)
    rm ${FILE}.bin
    cp ${PROG_FPGA_DIR}/patched/series2/${FPGA_TYPE}/progfpga_multiboot install_rev_${1}
}

make_install b
make_install c

