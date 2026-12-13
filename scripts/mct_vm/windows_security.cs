// Local Windows helper compiled by PowerShell's built-in Add-Type. Inspect the
// object through a no-follow handle, so ACL and reparse/link checks refer to the
// same object even if an untrusted process created the path first.
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

public static class MctFileSecurity {
    [StructLayout(LayoutKind.Sequential)]
    struct FileInfo {
        public uint Attributes;
        public System.Runtime.InteropServices.ComTypes.FILETIME Creation, Access, Write;
        public uint Volume, SizeHigh, SizeLow, Links, IndexHigh, IndexLow;
    }
    public sealed class Metadata {
        public string Sddl;
        public uint Attributes, Links;
    }
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern SafeFileHandle CreateFile(string name, uint access, uint share,
        IntPtr security, uint disposition, uint flags, IntPtr template);
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool GetFileInformationByHandle(SafeFileHandle h, out FileInfo info);
    [DllImport("advapi32.dll")]
    static extern uint GetSecurityInfo(SafeFileHandle h, uint objectType, uint info,
        out IntPtr owner, out IntPtr group, out IntPtr dacl, out IntPtr sacl, out IntPtr descriptor);
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern bool ConvertSecurityDescriptorToStringSecurityDescriptor(IntPtr descriptor,
        uint revision, uint info, out IntPtr text, out uint size);
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern bool ConvertStringSecurityDescriptorToSecurityDescriptor(string text,
        uint revision, out IntPtr descriptor, out uint size);
    [DllImport("advapi32.dll", SetLastError=true)]
    static extern bool GetSecurityDescriptorDacl(IntPtr sd, out bool present, out IntPtr dacl, out bool defaulted);
    [DllImport("advapi32.dll")]
    static extern uint SetSecurityInfo(SafeFileHandle h, uint objectType, uint info,
        IntPtr owner, IntPtr group, IntPtr dacl, IntPtr sacl);
    [DllImport("kernel32.dll")]
    static extern IntPtr LocalFree(IntPtr h);

    static SafeFileHandle Open(string path, uint access) {
        // FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, OPEN_EXISTING.
        // No FILE_SHARE_DELETE. Do not follow the terminal reparse point.
        var h = CreateFile(path, access, 3, IntPtr.Zero, 3, 0x02200000, IntPtr.Zero);
        if (h.IsInvalid) { int error = Marshal.GetLastWin32Error(); h.Dispose(); throw new Win32Exception(error, path); }
        return h;
    }
    static Metadata Inspect(SafeFileHandle h) {
        FileInfo f;
        if (!GetFileInformationByHandle(h, out f)) throw new Win32Exception(Marshal.GetLastWin32Error());
        if ((f.Attributes & 0x400) != 0) throw new InvalidOperationException("Reparse point refused");
        IntPtr owner, group, dacl, sacl, sd;
        uint error = GetSecurityInfo(h, 1, 5, out owner, out group, out dacl, out sacl, out sd);
        if (error != 0) throw new Win32Exception((int)error);
        try {
            IntPtr text; uint size;
            if (!ConvertSecurityDescriptorToStringSecurityDescriptor(sd,1,5,out text,out size))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            try { return new Metadata { Sddl=Marshal.PtrToStringUni(text), Attributes=f.Attributes, Links=f.Links }; }
            finally { LocalFree(text); }
        } finally { LocalFree(sd); }
    }
    public static Metadata Inspect(string path) {
        using (var h=Open(path,0x20080)) return Inspect(h); // READ_CONTROL | FILE_READ_ATTRIBUTES
    }
    // Change only the DACL of the exact directory whose previously observed
    // SDDL still matches. Never follow a terminal junction to change its target.
    public static void RevokeDirectory(string path, string expected, string replacement) {
        using (var h=Open(path,0x60080)) { // READ_CONTROL | WRITE_DAC | FILE_READ_ATTRIBUTES
            var actual=Inspect(h);
            if ((actual.Attributes & 0x10)==0 || actual.Sddl!=expected)
                throw new InvalidOperationException("Directory changed before revocation");
            IntPtr sd; uint size;
            if (!ConvertStringSecurityDescriptorToSecurityDescriptor(replacement,1,out sd,out size))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            try {
                bool present, defaulted; IntPtr dacl;
                if (!GetSecurityDescriptorDacl(sd,out present,out dacl,out defaulted) || !present || dacl==IntPtr.Zero)
                    throw new InvalidOperationException("Invalid replacement DACL");
                uint error=SetSecurityInfo(h,1,0x80000004,IntPtr.Zero,IntPtr.Zero,dacl,IntPtr.Zero);
                if (error!=0) throw new Win32Exception((int)error);
            } finally { LocalFree(sd); }
        }
    }
    // Temporary exam recovery. Pin both objects before any change, refuse
    // terminal reparse points, hard links and a disk still open by VMware.
    public static void EmergencyAcl(string directory, string disk, string expectedDirectory,
                                    string expectedDisk, string directoryDacl, string diskDacl,
                                    bool changeDisk) {
        using (var folder=Open(directory,0x60080))
        using (var file=CreateFile(disk,0x60080,0,IntPtr.Zero,3,0x02200000,IntPtr.Zero)) {
            if (file.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error(),disk);
            var d=Inspect(folder); var f=Inspect(file);
            if ((d.Attributes & 0x10)==0 || (f.Attributes & 0x10)!=0 || f.Links!=1 ||
                d.Sddl!=expectedDirectory || f.Sddl!=expectedDisk)
                throw new InvalidOperationException("VM directory or disk changed before emergency ACL update");
            // File first: if the directory update fails, a retry can finish it.
            if (changeDisk) SetEmergencyDacl(file,diskDacl);
            SetEmergencyDacl(folder,directoryDacl);
        }
    }
    static void SetEmergencyDacl(SafeFileHandle h, string replacement) {
        IntPtr sd; uint size;
        if (!ConvertStringSecurityDescriptorToSecurityDescriptor(replacement,1,out sd,out size))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        try {
            bool present, defaulted; IntPtr dacl;
            if (!GetSecurityDescriptorDacl(sd,out present,out dacl,out defaulted) || !present || dacl==IntPtr.Zero)
                throw new InvalidOperationException("Invalid emergency DACL");
            uint error=SetSecurityInfo(h,1,0x80000004,IntPtr.Zero,IntPtr.Zero,dacl,IntPtr.Zero);
            if (error!=0) throw new Win32Exception((int)error);
        } finally { LocalFree(sd); }
    }

}
