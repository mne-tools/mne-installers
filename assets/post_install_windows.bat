@ECHO OFF

echo %TIME%
echo Configuring Python to ignore user-installed local packages.
"%PREFIX%\Scripts\conda" env config vars set PYTHONNOUSERSITE=1

echo Disabling mamba package manager banner.
"%PREFIX%\Scripts\conda" env config vars set MAMBA_NO_BANNER=1

echo Pinning BLAS implementation to OpenBLAS.
echo libblas=*=*openblas >> "%PREFIX%\conda-meta\pinned"

echo %TIME%
REM Single-user installs (.nonadmin) inherit the right permissions from the install directory
if not exist "%PREFIX%\.nonadmin" echo Setting read/write permissions on the Python installation to %USERNAME% (this can take a few minutes!).
if not exist "%PREFIX%\.nonadmin" icacls "%PREFIX%" /grant "%USERNAME%:(OI)(CI)M" /c /t /q

echo %TIME%
echo Running mne sys_info.
"%PREFIX%\Scripts\conda" run mne sys_info -a || echo
echo %TIME%
